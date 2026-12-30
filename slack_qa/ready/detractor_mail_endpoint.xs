// READY, NOT APPLIED. NOT RUN: XanoScript cannot be checked without writing it. A live Xano write: its own yes.
//
// WHERE: API group "slack" (id 3), query detractor/reply_send, verb POST.
// URL (the bot's DETRACTOR_MAIL_URL): https://xqtb-2ma7-ijfy.n7e.xano.io/api:aow91bcd/detractor/reply_send
// BEFORE: the owner makes the Xano setting DETRACTOR_MAIL_SECRET (a new random value, 32 or more characters, not the
// export secret) and puts the same value on the bot. $env.brevo_api_key is the key live email functions already use.
// No table change.
//
// WHAT: one plain-text email from hello@ through Brevo (Brevo refuses calls from the bot's host), a copy to hello@.
// Only for a rating of 1 to 3 stars. mode "live": to the address of the account that owns the rating (never passed in).
// mode "test": only to test_to, which must end in @tulletogether.com. The bot side is slack_qa/detractor.py.
// ONE EMAIL PER RATING IS THE BOT'S GUARD ONLY (its claim file): this endpoint would send the same rating again.
//
// REFUSAL TESTS after applying (none of them may send). Base body: {"secret": <real>, "rating_id": <a 1 to 3 star
// rating>, "subject": "Endpoint test", "body": "Endpoint test body.", "mode": "test",
// "test_to": "hello@tulletogether.com"}
//   1. secret = 32 x's                    -> 403 "Invalid or missing secret."
//   2. no rating_id                       -> 400
//   3. rating_id of a 5 star rating       -> 400 "Replies are only for 1 to 3 star ratings."
//   4. test_to = "someone@example.com"    -> 400 "Test mode sends only to our own domain."
// SUCCESS TEST (test mode): the base body as it is -> 200 {"outcome": "sent", "status": 201}; the mail is in hello@'s
// inbox with that subject and body (this proves the list was not swallowed). The couple gets nothing. With another
// @tulletogether.com test_to, hello@ also gets the copy.
//
// UNDO: delete this endpoint (only the bot calls it).
//
// XanoScript trap (2026-12-29): a |push: filter inside an object literal swallows every key after it. Lists are built
// in their own variables with array.push, as in couple_inbox/mail_send.
query "detractor/reply_send" verb=POST {
  api_group = "slack"

  input {
    text secret filters=trim {
      sensitive = true
    }

    int rating_id filters=min:1
    text subject filters=trim|max:150
    text body filters=max:2500 {
      sensitive = true
    }

    text mode filters=trim|lower
    text test_to? filters=trim|lower {
      sensitive = true
    }
  }

  stack {
    precondition (($env.DETRACTOR_MAIL_SECRET|to_text|strlen) >= 32 && $input.secret == $env.DETRACTOR_MAIL_SECRET) {
      error_type = "accessdenied"
      error = "Invalid or missing secret."
    }

    precondition ($input.subject != "" && $input.body != "") {
      error_type = "inputerror"
      error = "subject and body are required."
    }

    precondition ($input.mode == "test" || $input.mode == "live") {
      error_type = "inputerror"
      error = "mode must be test or live."
    }

    var $test_to {
      value = $input.test_to|to_text
    }

    // error messages never carry an address
    precondition ($input.mode == "live" || (($test_to|ends_with:"@tulletogether.com") && ($test_to|split:"@"|count) == 2)) {
      error_type = "inputerror"
      error = "Test mode sends only to our own domain."
    }

    db.get nps_response {
      field_name = "id"
      field_value = $input.rating_id
    } as $rating

    precondition ($rating != null && $rating.user_id > 0) {
      error_type = "inputerror"
      error = "That rating has no account."
    }

    precondition ($rating.score >= 1 && $rating.score <= 3) {
      error_type = "inputerror"
      error = "Replies are only for 1 to 3 star ratings."
    }

    db.get user {
      field_name = "id"
      field_value = $rating.user_id
      output = ["id", "email"]
    } as $account

    precondition ($account != null && ($account.email|to_text|trim) != "") {
      error_type = "inputerror"
      error = "The account has no email address (it may have been deleted)."
    }

    // ep308 is public and takes the client's user_id: the account's address must be the one on the rating
    precondition (($account.email|to_lower|trim) == ($rating.user_email|to_text|to_lower|trim)) {
      error_type = "inputerror"
      error = "The address on the account is not the one on the rating."
    }

    var $to {
      value = $account.email|to_lower|trim
    }

    conditional {
      if ($input.mode == "test") {
        var.update $to {
          value = $test_to
        }
      }
    }

    var $to_list {
      value = []
    }

    array.push $to_list {
      value = {email: $to}
    }

    var $mail {
      value = {
        sender     : {name: "Tulle Together", email: "hello@tulletogether.com"}
        to         : $to_list
        replyTo    : {email: "hello@tulletogether.com"}
        subject    : $input.subject
        textContent: $input.body
      }
    }

    // the copy to hello@ (not twice when hello@ is already the one it goes to)
    conditional {
      if ($to != "hello@tulletogether.com") {
        var $bcc_list {
          value = []
        }

        array.push $bcc_list {
          value = {email: "hello@tulletogether.com"}
        }

        var.update $mail {
          value = $mail|set:"bcc":$bcc_list
        }
      }
    }

    var $key_header {
      value = "api-key: " ~ $env.brevo_api_key
    }

    // sent | refused | unknown
    var $outcome {
      value = "unknown"
    }

    var $code {
      value = 0
    }

    var $message {
      value = ""
    }

    try_catch {
      try {
        api.request {
          url = "https://api.brevo.com/v3/smtp/email"
          method = "POST"
          params = $mail
          headers = []
            |push:"Content-Type: application/json"
            |push:$key_header
          timeout = 15
        } as $brevo

        var.update $code {
          value = $brevo.response.status
        }

        // api.request does not throw on a refusal: read the status
        conditional {
          if ($code >= 400) {
            var.update $message {
              value = $brevo.response.result|get:"message":""
            }
          }
        }
      }

      catch {
        var.update $message {
          value = "Brevo did not answer"
        }
      }
    }

    conditional {
      if ($code >= 200 && $code < 300) {
        var.update $outcome {
          value = "sent"
        }
      }

      elseif ($code >= 400 && $code < 500) {
        var.update $outcome {
          value = "refused"
        }
      }
    }
  }

  response = {outcome: $outcome, status: $code, message: $message}

  // no request history: it would keep the address and the secret
  history = false
}
