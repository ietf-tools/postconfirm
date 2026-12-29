Postconfirm
===========

This is a milter that provides a challenge mechanism when encountering new senders. It does this by maintaining a list of confirmed email addresses and allowing messages from those senders through unchallenged. Where a sender is unknown then the email is stored and a challenge is issued, in the form of an email to be responded to. If the challenge is met then the sender is added to the list of confirmed emails and any stored emails from the sender are released back into the mail system. Whilst the challenge is active, any other incoming emails from the sender that should be challenged will be added to the log.

Whilst the previous version used files, this version uses a Postgres database. This makes it easier to deploy in a containerised environment since only the static configuration files needs to be provided. No special extensions or features are required in the database

In addition, the destination email addresses are examine to determine whether to `challenge` or `ignore` the message. 

The milter is configured using a file in the [CFG](https://docs.red-dove.com/cfg/intro.html) format, which is the current implementation of the previous configuration parser.

Challenge Process
-----------------

The first step is to determine whether this is a challenge response. If it is then the sender action will be updated to `accept` and any stored emails will be reinjected. The processing ends with the response email itself being `discard`ed.


Next the recipients are checked to determine if any require a challenge to have been met. The Challenge system uses a set of challenge handlers, each of which will identify the action to take. These are:

* `unknown`, the starting state. Returning this indicates that the handler has no opinion.
* `challenge`, which indicates that the handler requires the sender to be challenged.
* `ignore`, which indicates that the handler requires the message to be transmitted.

For each recipient, each handler is tried in turn and the action for that recipient updated on the following basis:

```mermaid
stateDiagram
    unknown --> challenge
    unknown --> ignore
    challenge --> ignore
```

This flow accounts for the fact that a wide `challenge` is the most likely configuration with just some specific overrides.

If any recipient requires the sender to be challenged then the sender address will be looked up in the Senders.

* If they are `unknown` (explicitly, or not present in the database) or `expired` then the sender will move to the `confirm`  and the challenge will be sent. The incoming email will be stored and processing stops with the incoming email being `discard`ed.
* If they are `confirm`ing then the message will be stored and processing stops with the incoming email being `discard`ed.
* If they have the `accept` action then processing stops with no further action.
* If they have the `reject` action then processing stops with the incoming email being `reject`ed.
* If they have the `discard` action the processing stops with the incoming email being `discard`ed.

An `expired` sender did not respond to the challenge confirmation before their messages were purged.

A sender can be moved from `confirm` to `accept` by something other than their reply, such as a script that syncs an allowlist into the `senders` table. Their stored messages are not released at that point, but a valid reply to the challenge still releases them, as long as the script leaves the `ref` column alone.

Mail with a null return path (`MAIL FROM:<>`, such as a bounce) cannot be challenged (RFC 3834). If any recipient requires a challenge the incoming email is `reject`ed, including for any other recipients, and otherwise it is accepted. No sender state is read or changed.

The difference between `reject` and `discard` is how the MTA responds to the sending client. In the case of `reject` it will return an error message, indicating that the message was not accepted. In the case of `discard` it will return a success message, indicating that the message was accepted, but then silently drop the message with no further delivery attempts.

Challenges
----------

Matches can be made on the basis of a specific email address or a regular expression. Each challenge configuration is queried for an exact match to the specific email address, and if no match, for a list of regular expression patterns to match against. Patterns are "full match", ie they must match the whole email. 
There are two handlers built in:

* `internal`, which uses a table in the database.
* `query`, which allows allows a SQL query to be executed against a Postgres database.


### Internal

There is no configuration for this handler, and if no challenges are configured this will be added automatically. If there are multiple challenges then it's position in the challenge order is set by using an empty object, and it will only be used if this exists.

The table has the following columns:

| Column         | Values                               | Description                                                                                        |
|----------------|--------------------------------------|----------------------------------------------------------------------------------------------------|
| challenge      | Email Address, or Regular Expression | The email address to match, or the regular expression to match, as indicated by `challenge_type`.' |
| challenge_type | `E` or `P`                           | `E` indicates a specific `E`mail, and `P` indicates a `P`attern match.                             |
| action_to_take | `challenge` or `ignore`              | The action that this match should trigger.                                                         |


### Query

This handler allows for arbitrary queries to be used. For example, this could be used to find mailing lists. At least one query string should be provided.

An `action_query` is used to locate exact matches, and only the first result will be used. The action to take should be the only column returned. This will be executed with the `local_part` and `domain` query parameters.

A `pattern_query` is used to return a list of regular expressions and corresponding action. This should return rows consisting of the pattern and action columns. There are no query parameters.

| Key           | Type    | Description                                                                            |
|---------------|---------|----------------------------------------------------------------------------------------|
| name          | string  | A descriptive name for this challenge, used when logging.                              |
| type          | `query` | A fixed value indicating that this is a query challenge.                               |
| action_query  | string  | The SQL to execute to find an exact match.                                             |
| pattern_query | string  | The SQL to execute to return any patterns to match.                                    |
| db            | object  | The details of the Postgres database to query. See the main configuration for details. |


Configuration
-------------

### Main Configuration

| Key                 | Type             | Description                                                                                                         |
|---------------------|------------------|---------------------------------------------------------------------------------------------------------------------|
| log                 | object           | Settings relating to logging                                                                                        |
| log.level           | string/integer   | Log level to apply, eg `DEBUG`.                                                                                     |
| milter_port         | integer          | The port for the milter to listen on. Defaults to `1999`.                                                           |
| purge               | object           | Settings relating to purging stored messages                                                                        |
| purge.time_to_live  | integer          | Number of seconds to keep stored messages before discarding them. Default is 86400 seconds (1 day)                  |
| db                  | object           | Settings relating to the database                                                                                   |
| db.name             | string           | The name of the database                                                                                            |
| db.user             | string           | The user to connect to the database with                                                                            |
| db.password         | string           | The password to connect to the database with                                                                        |
| db.host             | string           | The hostname of the database                                                                                        |
| db.port             | integer          | The port to connect to the database on                                                                              |
| smtp_host           | string           | The hostname used to reinject messages/send challenges                                                              |
| smtp_port           | integer          | The port used to reinject messages/send challenges. Defaults to `5432`.                                             |
| mail_template       | string           | The path to the mustache template for the challenge email                                                           |
| admin_address       | string           | The email address that people can use to contact the administrator                                                  |
| remail_sender       | string           | The email address used as the SMTP FROM when sending emails                                                         |
| key_file            | string           | The path to the file containing the bytes for the key used to validate the confirmations                            |
| challenges          | array of objects | Challenge handler configurations. See [Challenge Handlers](#challenges). Defaults to the internal handler only.     |
| resend_confirmation | boolean          | Should a new challenge be sent if a new email is received whilst the sender is being challenged. Defaults to False. |
| bulk_regex          | string           | Case-insensitive pattern for `Precedence` values treated as automated. Defaults to `(junk\|list\|bulk\|auto_reply)`. Use `(?!)` to never match. |
| auto_submitted_regex | string          | Case-insensitive pattern for `Auto-Submitted` values treated as automated. Defaults to any value other than `no`.   |
| spam_hold_level     | integer          | Mail with at least this many `*` in `X-Spam-Level` is held without a challenge. See [Mail marked as spam](#mail-marked-as-spam). Defaults to 0 (off). |
| dkim_authserv_id    | string           | The authserv-id of rspamd's `Authentication-Results` header. When set, a header From that rspamd verified with DKIM is used as the sender. See [DKIM-verified sender](#dkim-verified-sender). Defaults to empty (off). |
| dkim_alignment      | string           | `strict`: the DKIM `d=` domain must equal the From domain. `relaxed`: it may also be a parent of the From domain. Defaults to `strict`. |

### Loop protection (RFC 3834)

A message is automated if it has an `Auto-Submitted` header with any value other than `no`, or a `Precedence` header matching `bulk_regex`. Automated mail never causes a challenge to be sent:

* If the sender would otherwise be challenged the mail is held in the stash and the sender's state does not change. It is released if the sender later confirms from a normal message, and is otherwise purged after `purge.time_to_live`. A sender who only sends automated mail is never challenged, so that mail is lost when it is purged, including any copies for unprotected recipients.
* An automated message containing a valid challenge token does not confirm the sender.
* Mail to unprotected recipients, and mail from accepted senders, is not affected.

`List-*` headers are not considered.

### Mail marked as spam

When `spam_hold_level` is set, a message whose `X-Spam-Level` has at least that many `*` (added by the spam filter milter, which must run before postconfirm) is treated like automated mail: if the sender would otherwise be challenged, the mail is held without a challenge and the sender's state does not change. This stops challenges going to spammers. A person whose first message is marked will not hear back until they send an unmarked message, which is challenged as normal; confirming then releases both. If several `X-Spam-Level` headers are present the highest counts. A challenge reply that is itself marked still confirms the sender.

### DKIM-verified sender

By default the sender is the envelope sender (`MAIL FROM`). When `dkim_authserv_id` is set, the header From is used as the sender instead if all of these hold:

* there is exactly one `From:` header, holding exactly one address;
* there is exactly one `Authentication-Results` header whose authserv-id is `dkim_authserv_id`;
* it reports `dkim=pass` for a signature whose `header.d` is a hostname aligned with the From domain (see `dkim_alignment`). Only the first `header.d` of each result is read, and quoted values (eg a selector containing spaces) are read whole.

Otherwise, including `dkim=fail`, `temperror`, `permerror` and `none`, and mail rspamd did not mark, the envelope sender is used as before.

The sender is what is looked up for accept, reject and discard, what the stash is kept under, and where the challenge is sent. Mail with a null return path, and outbound challenges, are always judged on the envelope.

Senders who were confirmed or listed under their envelope address before this was turned on keep working: if the header From has no decision of its own (it is unknown, expired, or waiting on a challenge), an `accept`, `reject` or `discard` recorded for the envelope is used. `never_allow` applies if either address is listed. A challenge reply confirms whichever of the two addresses its token was sent to.

Every stashed message records both its envelope sender and its header From (`stash.envelope_from` and `stash.header_from`, from `sql/0004.sql`). Released mail is sent with the envelope sender it arrived with, so bounces still go to the list or bulk sender's bounce address.

Log lines keep the envelope sender where it was and add `identity:<address>` when the header From was used.

**This trusts rspamd's header, so rspamd must remove forged ones.** postconfirm ignores the header if more than one carries the authserv-id, but cannot detect a single forged one. Before turning this on:

* rspamd's `milter_headers` module must have `authentication-results` in `use`, and also in `authenticated_headers` and `local_headers`. Otherwise mail from authenticated or local clients is skipped, and any `Authentication-Results` header they include is passed through untouched. `remove_ar_from` must be unset, so that rspamd removes every existing `Authentication-Results` header.
* Postfix's `milter_default_action` for rspamd must be `tempfail`, so that mail is never passed on unchecked while rspamd is down.
* rspamd must run before postconfirm.
* Released mail must not pass back through postconfirm (`smtp_host` must not run this milter). It is released with its original envelope sender, so if it came back and DKIM failed on the second pass it would be held again and challenged at that envelope.
* Set `dkim_authserv_id` to the first token of the `Authentication-Results` header on a delivered message. rspamd uses the MTA name it is given, or its own hostname.

Things that change once it is on:

* Challenges go to the header From. Mail from a signed `noreply@` address is challenged there and the challenge is never read.
* A mailing list that rewrites From to its own address, and signs it, is one sender: one confirmation covers every poster to that list.
* A message genuinely signed by a confirmed sender is accepted even if someone else resends it.
* The same person can be stored under both addresses, eg if verification fails temporarily for one message. Each address releases only its own stash.
* `release_one.py`, `purge_stash.py` and `extract_confirmed_accounts.py` work with the sender, which is now the header From for verified mail.

In the Helm chart this is off unless `postconfirm.dkim_identity.enabled` is `true`, which also requires `postconfirm.dkim_identity.authserv_id` (and optionally `alignment`). Both addresses are recorded with stashed mail whether or not it is enabled.

Apply `sql/0004.sql` before deploying this version: postconfirm refuses to start if the database it can reach is missing these columns, since every stashed message would otherwise be lost.

### Legacy Configuration

These settings are used to populate the database with existing data and for transitioning from file-based to database management.

| Key              | Type             | Description                                                                                     |
|------------------|------------------|-------------------------------------------------------------------------------------------------|
| confirmlist      | string           | The path to the file containing the managed list of emails that have been confirmed             |
| allowlists       | array of strings | The paths to the files containing the addresses that should always be allowed to send.          |
| allowregex       | array of strings | The paths to the files containing patterns for addresses that should always be allowed to send. |
| rejectlists      | array of strings | The paths to the files containing the addresses that should always be rejected.                 |
| rejectregex      | array of strings | The paths to the files containing patterns for addresses that should always be rejected.        |
| discardlists     | array of strings | The paths to the files containing the addresses that should always be discarded.                |
| discardregex     | array of strings | The paths to the files containing patterns for addresses that should always be discarded.       |
| challengelists   | array of strings | The paths to the files containing the recipients that should trigger a challenge.               |
| challengeregex   | array of strings | The paths to the files containing patterns for recipients that should trigger a challenge.      |
| nochallengelists | array of strings | The paths to the files containing the recipients that should not trigger a challenge.           |
| nochallengeregex | array of strings | The paths to the files containing patterns for recipients that should not trigger a challenge.  |
| mail_cache_dir   | string           | The path to the directory in which the stored messages are kept                                 |

*Note:* For historic reasons `white` and `black` are accepted as synonyms for `allow` and `reject` respectively, but this is officially deprecated.

### Example

```
smtp_host: 'smtp.example.com'
smtp_port: 1025

mail_template: "/app/samples/confirm.email.mustache"
admin_address:	"admin@example.com"
remail_sender: 'noreply@example.com'

key_file: "/app/samples/hash_key"

db: {
    name: 'postconfirm',
    user: 'postconfirm',
    password: 'foobar',
    host: 'postgres',
    # port: 5432,
}

log: {
    level: "DEBUG"
}

purge: {
    time_to_live: 84000
}

challenges: [
    { },
    {
        name: "foobar",
        type: "query",
        action_query: "SELECT action_to_take FROM foobar WHERE local_part=%(local_part)s AND domain_part=%(domain)s"
        db: {
            name: 'postconfirm',
            user: 'postconfirm',
            password: 'foobar',
            host: 'postgres',
        }
    }
]
milter_port: 1999

# Settings for import/migration.

confirmlist: "/app/samples/confirmed"
allowlists: [ "/app/samples/allowlist", "/app/samples/allow-whitelist" ]
allowregex: [ "/app/samples/allowregex" ]
rejectlists: [ "/app/samples/rejectlist" ]
rejectregex: [ "/app/samples/rejectregex" ]
discardlists: [ "/app/samples/discard" ]
discardregex: [ "/app/samples/discardregex" ]
# challengelists: [ "/a/challenge/list" ]
nochallengelists: [ "/app/samples/nochallengelist" ]
challengeregex: [ "/app/samples/challengeregex" ]
# nochallengeregex: [ "/a/no-challenge/regex" ]

mail_cache_dir: "/app/samples/cache/"

```


Database Initialisation
-----------------------

The schema is constructed by applying the files in the `sql/` directory in numerical order.

Utilities
---------

### extract_confirmed_accounts

This prints out the email addresses, one per line, that the postconfirm system (including legacy) has marked as having confirmed their email address (ie they are in the `accept` state.) This does not include entries imported from the accept lists.

This can be used to regenerate the file used for the `confirmlist`.

### release_one

This releases the stashed messages for one sender, given as an argument. For mail whose header From was verified (see [DKIM-verified sender](#dkim-verified-sender)) this is the header From address, not the envelope sender.

### purge_stash

This removes all the stored emails that are older than the Time To Live. This makes use of the `purge.time_to_live` configuration entry, but a value can also be specified using the `--ttl` argument. If a sender has no more stored emails and is in the `confirm` state they will moved to `expired` which will cause the confirmation process to restart on their next messaage.

The `-n` or `--dry-run` arguments will run the code without actually modifying the database. This is most useful if the `log.level` is set to `DEBUG` as this will then output what was being purged.

*Note:* With a dry run the script will under-report the number of senders being marked as `expired` since senders will still have their stored emails.

### update_static_lists

This replaces the imported sender actions and in-progress confirmations and makes them reflect the data in the configured source files.

For each type of data the static data table is truncated within a transaction and the new data loaded. Only on completion will the transaction be committed. This is both the most performant and the safest option as there is no period when the tables are empty. The actual update can be skipped by using the `-n` or `--dry-run` parameters.

There are 3 data sets:

* Senders: This covers the allow, reject, and discard lists
* In Progress: This covers the confirmations currently ongoing
* Challenges: This covers the challenge and no challenge lists

They are loaded in that order but a specific set can be skipped using the `--skip-senders`, `--skip-in-progress` or `--skip-challenges` parameter.

Any invalid entries will be logged (eg regexps that do not compile). Any missing files will be skipped.
