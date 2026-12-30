// READY, NOT APPLIED. NOT RUN: XanoScript cannot be checked without writing it. A live Xano write and a NEW way to send
// mail to any account: it needs its own yes from the owner, apart from the rating-reply endpoint.
//
// WHERE: API group "slack" (id 3), query couple/email_send, verb POST. The bot's COUPLE_MAIL_URL.
// BEFORE: a new Xano setting COUPLE_MAIL_SECRET (random, 32+ characters, not shared with any other endpoint) and the same
// value on the bot. $env.brevo_api_key is the key live email functions already use. No table change.
//
// WHAT: one plain-text email from hello@ to the address of account user_id, copy to hello@. mode "test": only to
// test_to on @tulletogether.com. ONE SEND PER DRAFT and one per account per 24 h are the BOT's guards only.
// NOT CHECKED: whether an unsubscribe flag should block a one-to-one support reply. Decide before applying.
//
// REFUSAL TESTS (none may send): wrong secret -> 403; no user_id -> 400; user_id that does not exist -> 400;
// test_to outside our domain -> 400. SUCCESS TEST: mode test -> 200 {"outcome": "sent"}, mail in hello@'s inbox.
// UNDO: delete this endpoint.
query "couple/email_send" verb=POST {
  api_group = "slack"

  input {
    text secret filters=trim {
      sensitive = true
    }

    int user_id filters=min:1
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
    precondition (($env.COUPLE_MAIL_SECRET|to_text|strlen) >= 32 && $input.secret == $env.COUPLE_MAIL_SECRET) {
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

    // the address is never an input: it is the one on the account
    db.get user {
      field_name = "id"
      field_value = $input.user_id
      output = ["id", "email"]
    } as $account

    precondition ($account != null && ($account.email|to_text|trim) != "") {
      error_type = "inputerror"
      error = "That account has no email address (or does not exist)."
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
