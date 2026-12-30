// READY, NOT APPLIED. NOT RUN: XanoScript cannot be checked without writing it. A live Xano write: its own yes.
// WHERE: API group "slack" (id 3), query reports/brevo_stats, verb POST. The bot's BREVO_STATS_URL.
// BEFORE: a new Xano setting BREVO_STATS_SECRET (random, 32+ characters) and the same value on the bot.
// WHAT: read-only. The last 10 sent campaigns' totals and the transactional totals for the last N days. No contact,
// address or name of a person is returned. Brevo's field names below come from its API docs, NOT CHECKED against a reply:
// the success test must compare one campaign's delivered count with the Brevo screen. UNDO: delete the endpoint.
query "reports/brevo_stats" verb=POST {
  api_group = "slack"

  input {
    text secret filters=trim {
      sensitive = true
    }

    int days?=30 filters=min:1|max:90
  }

  stack {
    precondition (($env.BREVO_STATS_SECRET|to_text|strlen) >= 32 && $input.secret == $env.BREVO_STATS_SECRET) {
      error_type = "accessdenied"
      error = "Invalid or missing secret."
    }

    var $to {
      value = now|format_timestamp:"Y-m-d":"UTC"
    }

    var $from {
      value = now|transform_timestamp:"-" ~ $input.days ~ " days":"UTC"|format_timestamp:"Y-m-d":"UTC"
    }

    var $key_header {
      value = "api-key: " ~ $env.brevo_api_key
    }

    var $headers {
      value = []
    }

    array.push $headers {
      value = $key_header
    }

    api.request {
      url = "https://api.brevo.com/v3/emailCampaigns?status=sent&limit=10&sort=desc&statistics=globalStats"
      method = "GET"
      headers = $headers
      timeout = 15
    } as $list

    api.request {
      url = "https://api.brevo.com/v3/smtp/statistics/aggregatedReport?startDate=" ~ $from ~ "&endDate=" ~ $to
      method = "GET"
      headers = $headers
      timeout = 15
    } as $smtp

    // api.request does not throw on a refusal: read the status
    precondition ($list.response.status == 200 && $smtp.response.status == 200) {
      error_type = "standard"
      error = "Brevo refused the read."
    }

    var $campaigns {
      value = []
    }

    foreach ($list.response.result|get:"campaigns":[]) {
      each as $c {
        var $s {
          value = $c|get:"statistics":{}|get:"globalStats":{}
        }

        var $row {
          value = {}
            |set:"name":$c.name
            |set:"sent_on":($c|get:"sentDate":"")
            |set:"delivered":($s|get:"delivered":0)
            |set:"opens":($s|get:"uniqueViews":0)
            |set:"clicks":($s|get:"uniqueClicks":0)
            |set:"unsubscribed":($s|get:"unsubscriptions":0)
        }

        array.push $campaigns {
          value = $row
        }
      }
    }
  }

  response = {from: $from, to: $to, campaigns: $campaigns, transactional: $smtp.response.result}

  history = false
}
