# Slice 3, READY, NOT APPLIED: the low-rating alert posts at the star tap (ep308 nps/response)

A live Xano write on the endpoint that records every rating: its own yes. XanoScript below is not run.

## Three things to decide before applying
1. A comment posted as a thread reply is NOT seen by the bot's #feedback watcher, the roll-up or the weekly digest
   (they read top-level messages). A low rating's words would drop out of all three until the bot also reads replies.
2. Threading needs `chat.postMessage` (an incoming webhook returns no message id). A message posted that way with any
   app's token is not picked up by the watcher either (`feedback_watch.is_watchable` accepts webhook posts and people).
3. It needs a new column and two new Xano settings (below).
My pick: apply only after the bot reads alert replies. The draft flow does not depend on any of this: it reads the
rating row, not the message.

## Before-copy plan
1. Read ep308 (api group 4) with XanoScript; save it to `tulletogether/.claude/xano_backups/ep308_nps_response_pre_alert_at_tap_<date>.xs`.
2. Read it back and compare byte for byte. Stop if ep308 changed after 2026-11-03.
3. Undo = paste that file back. The new column and settings can stay; nothing else reads them.

## Needed first
- Table 77: add column `slack_ts` (text, not required, default empty). Add it on its own; do NOT use updateTableSchema
  (it strips validators on the other columns).
- Xano settings (owner types them): `nps_slack_bot_token` (bot token with chat:write, member of #feedback),
  `nps_slack_channel_id`. Either one empty = the endpoint behaves exactly as today.

## The change
Replace the whole block headed `// -- Slack, once, only on a real completion` (up to `var $result`) with this. The
Trustpilot block and everything above are untouched. Promoters are untouched.

```
    var $slack_sent {
      value = false
    }

    var $threaded {
      value = ($env.nps_slack_bot_token|to_text|strlen) > 0 && ($env.nps_slack_channel_id|to_text|strlen) > 0 && $bucket == "detractor"
    }

    // does this call owe the alert? A new low star now; or a completion whose alert never went out.
    var $owe_alert {
      value = false
    }

    conditional {
      if ($threaded && $input.stage == "score" && $existing == null && $proceed && $row_id > 0) {
        var.update $owe_alert {
          value = true
        }
      }

      elseif ($input.stage == "complete" && $existing != null && $existing.slack_posted_at == null) {
        var.update $owe_alert {
          value = true
        }
      }
    }

    // the comment that just landed (first one only, as stored above)
    var $new_comment {
      value = ""
    }

    conditional {
      if ($input.stage == "complete" && $existing != null && $input.comment != null && $input.comment != "" && ($existing.comment == null || $existing.comment == "")) {
        var.update $new_comment {
          value = $input.comment
        }
      }
    }

    conditional {
      if ($owe_alert) {
        db.get nps_response {
          field_name = "id"
          field_value = $row_id
        } as $now_row

        var $emoji {
          value = ":rotating_light:"
        }

        conditional {
          if ($bucket == "promoter") {
            var.update $emoji {
              value = ":star:"
            }
          }
        }

        var $who {
          value = "anonymous"
        }

        conditional {
          if ($now_row.user_email != null && $now_row.user_email != "") {
            var.update $who {
              value = $now_row.user_email
            }
          }
        }

        var $where {
          value = "unknown page"
        }

        conditional {
          if ($now_row.page != null && $now_row.page != "") {
            var.update $where {
              value = $now_row.page
            }
          }
        }

        var $comment_line {
          value = "_(no comment given)_"
        }

        conditional {
          if ($input.stage == "score") {
            var.update $comment_line {
              value = "_(no comment yet)_"
            }
          }

          elseif ($bucket == "promoter") {
            var.update $comment_line {
              value = "_(did not share)_"
            }

            conditional {
              if ($input.share_action == "shared") {
                var.update $comment_line {
                  value = ":outbox_tray: tapped Share Tulle"
                }
              }
            }
          }
        }

        conditional {
          if ($input.comment != null && $input.comment != "") {
            var.update $comment_line {
              value = "> " ~ $input.comment
            }
          }
        }

        var $slack_text {
          value = $emoji ~ " Rating " ~ ($final_score|to_text) ~ "/5 - " ~ $bucket ~ " | " ~ $cohort ~ " | " ~ $who ~ " | " ~ $where ~ "\n" ~ $comment_line
        }

        // CLAIM FIRST: a completion arriving while this post is in flight must not post a second alert
        db.patch nps_response {
          field_name = "id"
          field_value = $row_id
          data = {slack_posted_at: now}
          output = ["id"]
        } as $claimed

        var $posted {
          value = false
        }

        try_catch {
          try {
            conditional {
              if ($threaded) {
                var $auth {
                  value = "Authorization: Bearer " ~ $env.nps_slack_bot_token
                }

                api.request {
                  url = "https://slack.com/api/chat.postMessage"
                  method = "POST"
                  params = {channel: $env.nps_slack_channel_id, text: $slack_text}
                  headers = []
                    |push:"Content-Type: application/json; charset=utf-8"
                    |push:$auth
                  timeout = 10
                } as $api_resp

                // Slack answers 200 with ok=false on an error
                conditional {
                  if ($api_resp.response.status == 200 && $api_resp.response.result.ok) {
                    var.update $posted {
                      value = true
                    }

                    db.patch nps_response {
                      field_name = "id"
                      field_value = $row_id
                      data = {slack_ts: $api_resp.response.result.ts}
                      output = ["id"]
                    } as $ts_saved
                  }
                }
              }

              else {
                var $nps_hook {
                  value = $env.nps_slack_webhook_url
                }

                conditional {
                  if ($nps_hook == null || $nps_hook == "") {
                    var.update $nps_hook {
                      value = $env.slack_webhook_url
                    }
                  }
                }

                api.request {
                  url = $nps_hook
                  method = "POST"
                  params = {}|set:"text":$slack_text
                  headers = []
                    |push:"Content-Type: application/json"
                } as $hook_resp

                conditional {
                  if ($hook_resp.response.status >= 200 && $hook_resp.response.status < 300) {
                    var.update $posted {
                      value = true
                    }
                  }
                }
              }
            }
          }

          catch {
            debug.log {
              value = "nps: Slack did not answer"
            }
          }
        }

        conditional {
          if ($posted) {
            var.update $slack_sent {
              value = true
            }
          }

          else {
            // give the claim back so a retry can post
            db.patch nps_response {
              field_name = "id"
              field_value = $row_id
              data = {slack_posted_at: null}
              output = ["id"]
            } as $unclaimed
          }
        }
      }

      // the alert is already there: the comment follows, in its thread
      elseif ($threaded && $new_comment != "") {
        var $auth2 {
          value = "Authorization: Bearer " ~ $env.nps_slack_bot_token
        }

        var $reply {
          value = {channel: $env.nps_slack_channel_id, text: ("> " ~ $new_comment)}
        }

        conditional {
          if ($existing.slack_ts != null && $existing.slack_ts != "") {
            var.update $reply {
              value = $reply|set:"thread_ts":$existing.slack_ts
            }
          }
        }

        api.request {
          url = "https://slack.com/api/chat.postMessage"
          method = "POST"
          params = $reply
          headers = []
            |push:"Content-Type: application/json; charset=utf-8"
            |push:$auth2
          timeout = 10
        } as $reply_resp
      }
    }
```

## Read-back after applying (team test account only)
Tap 2 stars and close: one alert, "no comment yet". Another test account, 2 stars with words: one alert, words in its
thread. 5 stars: one message as today, Trustpilot path unchanged. The bar: never two alerts for one rating.
Known gap: `$bucket` for a deduped or unknown call is empty, so nothing posts (as intended).
