// READY, NOT APPLIED. NOT RUN: XanoScript cannot be checked without writing it. A live Xano write: its own yes.
// New endpoint detractor/reply_send in the "slack" API group (id 3). Sends ONE plain-text email from hello@ through
// Brevo, because Brevo refuses calls from the bot's host. The bot side is slack_qa/detractor.py (XanoSender).
// With rating_id and no `to`, it sends to the account on that rating: the bot never sees the address. With `to`
// (test mode) it sends only there, after the same look-up, so a test proves the look-up too.
//
// Before applying: confirm $env.ANALYTICS_EXPORT_SECRET and $env.brevo_api_key exist in Xano (names only).
// Undo: delete the endpoint (nothing else calls it).
// After applying, test in this order: wrong secret -> 403; unknown address -> refused; right secret, rating_id of a
// team test account and to = hello@tulletogether.com -> the mail arrives with subject and body (this proves the
// lists were not swallowed).
//
// XanoScript trap (2026-12-29): a |push: filter inside an object literal swallows every key after it. Lists are built
// in their own variables with array.push, as in couple_inbox/mail_send.
query "detractor/reply_send" verb=POST {
  api_group = "slack"

  input {
    text secret filters=trim {
      sensitive = true
    }

    int rating_id?
    text to? filters=trim|lower {
      sensitive = true
    }

    text subject filters=trim|max:150
    text body filters=max:2500 {
      sensitive = true
    }

    bool copy?
  }

  stack {
    precondition (($env.ANALYTICS_EXPORT_SECRET|to_text|strlen) > 0 && $input.secret == $env.ANALYTICS_EXPORT_SECRET) {
      error_type = "accessdenied"
      error = "Invalid or missing secret."
    }

    precondition ($input.subject != "" && $input.body != "") {
      error_type = "inputerror"
      error = "subject and body are required."
    }

    var $to {
      value = $input.to|to_text
    }

    // error messages never carry an address
    conditional {
      if ($input.rating_id > 0) {
        db.get nps_response {
          field_name = "id"
          field_value = $input.rating_id
        } as $rating

        precondition ($rating != null && $rating.user_id > 0) {
          error_type = "inputerror"
          error = "That rating has no account."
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

        conditional {
          if ($to == "") {
            var.update $to {
              value = $account.email|to_lower|trim
            }
          }
        }
      }
    }

    // Limits what a leaked secret could do: a typed address must be our own domain or an existing account.
    conditional {
      if ($input.to != null && $input.to != "") {
        db.get user {
          field_name = "email"
          field_value = $input.to
          output = ["id"]
        } as $known

        precondition ($known != null || ($input.to|ends_with:"@tulletogether.com")) {
          error_type = "inputerror"
          error = "That address has no account."
        }
      }
    }

    precondition ($to != "") {
      error_type = "inputerror"
      error = "Nobody to send to."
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

    conditional {
      if ($input.copy) {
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
