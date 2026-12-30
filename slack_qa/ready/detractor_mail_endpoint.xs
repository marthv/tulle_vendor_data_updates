// READY, NOT APPLIED. NOT RUN: XanoScript cannot be checked without writing it. A live Xano write: its own yes.
// New endpoint detractor/reply_send in the "slack" API group (id 3). Sends ONE plain-text email from hello@ through
// Brevo, because Brevo refuses calls from the bot's host. The bot side is slack_qa/detractor.py (XanoSender).
// It sends to ONE of two places: the account that owns the rating (no `to`; the bot never sees the address), or, in
// test mode, a `to` ending in @tulletogether.com. Nothing else. Only for a 1 to 3 star rating. A real send is claimed on
// the rating (table 77 reply_sent_at) BEFORE Brevo is called, so one rating gets one email; a test send claims nothing.
//
// Before applying, in this order: (1) the column in detractor_mail_column_77.md, its own yes; (2) the owner makes the
// Xano setting DETRACTOR_MAIL_SECRET (a new random value of 32 or more characters, not the export secret) and puts the
// same value on the bot; (3) confirm $env.brevo_api_key exists (names only).
// Undo: delete the endpoint (nothing else calls it).
// After applying, test in this order: wrong secret -> 403; a `to` outside tulletogether.com -> 400; a 4 or 5 star
// rating_id -> 400; a team test account's low rating with to = hello@tulletogether.com -> the mail arrives with subject
// and body (this proves the lists were not swallowed) and reply_sent_at stays empty; the same rating without `to` ->
// sent, reply_sent_at filled; the same call again -> outcome "already" and no second email.
// NOT CHECKED until then: that Xano accepts `lock = true` on db.get (if it refuses the line, remove it: the claim is then
// read-then-write) and that db.edit writes null back after a refusal.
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
    precondition (($env.DETRACTOR_MAIL_SECRET|to_text|strlen) >= 32 && $input.secret == $env.DETRACTOR_MAIL_SECRET) {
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
    // test mode: one address, on our own domain
    precondition ($to == "" || (($to|ends_with:"@tulletogether.com") && ($to|split:"@"|count) == 2)) {
      error_type = "inputerror"
      error = "A typed address must be one of ours."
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

    // a real send goes to the couple and is claimed on the rating first
    var $real {
      value = $to == ""
    }

    var $go {
      value = true
    }

    conditional {
      if ($real) {
        var.update $to {
          value = $account.email|to_lower|trim
        }

        var.update $go {
          value = false
        }

        db.transaction {
          stack {
            db.get nps_response {
              field_name = "id"
              field_value = $input.rating_id
              lock = true
            } as $locked

            conditional {
              if ($locked.reply_sent_at == null) {
                db.edit nps_response {
                  field_name = "id"
                  field_value = $input.rating_id
                  data = {reply_sent_at: "now"}
                } as $claimed

                var.update $go {
                  value = true
                }
              }
            }
          }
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

    // sent | refused | unknown | already
    var $outcome {
      value = "unknown"
    }

    var $code {
      value = 0
    }

    var $message {
      value = ""
    }

    conditional {
      if ($go) {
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

        // Brevo said no: nothing went, so give the claim back. No clear answer: keep it.
        conditional {
          if ($real && $outcome == "refused") {
            db.edit nps_response {
              field_name = "id"
              field_value = $input.rating_id
              data = {reply_sent_at: null}
            } as $released
          }
        }
      }

      else {
        var.update $outcome {
          value = "already"
        }

        var.update $message {
          value = "A reply for this rating was already claimed"
        }
      }
    }
  }

  response = {outcome: $outcome, status: $code, message: $message}

  // no request history: it would keep the address and the secret
  history = false
}
