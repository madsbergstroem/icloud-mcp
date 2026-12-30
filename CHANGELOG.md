# Changelog

What changed in each release, newest first. The GitHub release notes carry the full detail and the upgrade steps.
Update the Mac helper before the server whenever its version changes.

## Unreleased

- **Security fixes from upstream 0.15.0 (fork).** Taken over without the new features of that release:
  - The approval page shows everything a request sends: the HTML version of a mail and its source, other text parts, a different
    reply address, the content type of each file, and an event's repeat rule and link. Hidden characters are made visible, and
    such a request asks for a second confirmation. A mail whose recipients differ from the ones on the card is not sent.
  - A file added to a waiting mail is always listed on the card, whatever type the upload claims (found in the review of this fork).
  - `mail_send_draft` only sends a message that really is a draft, and changing a draft keeps its attachments.
  - Switches that guard something (`APPROVAL_LOCKED`, `DASHBOARD_SETTINGS`, `IMAP_SECURITY`, `SMTP_SECURITY`, `CALDAV_AUTH` and
    the on/off switches) stop the server at the start when their value is not understood, instead of falling back to the open setting.
  - The sign-in lockout counts by the address your own proxy reports, no longer by one a caller can write into the header.
    `CLIENT_IP_HEADER` names the header; `auto` suits Cloudflare Tunnel and one reverse proxy.
  - `python-multipart` 0.0.37 (CVE-2026-149228).
  - The Mac helper's undo fixes need the helper to be updated on the Mac as well.

- **Based on upstream 0.14.1 (fork).** The fork now carries everything up to upstream release 0.14.1.

- **An agent can be told how its requests ended (fork).** A client with MCP events can subscribe to `approval.status`: a request was
  sent, discarded or ran out, or it is not certain that it went out. The event carries ids, codes and a hash, never a text, name or
  recipient. Clients poll for it, or get it by a signed webhook when the URL's host is on `NOTICE_HOSTS`. A subscription lasts up to
  24 hours unless the client renews it, survives a restart, and ends when you sign the app out. Receivers under Settings, Notices
  work as before.

- **A client can watch for messages that did not go out (fork).** The server offers the MCP events extension (beta, SEP-3415) with the
  event `delivery.failed`: an approved iMessage, Beeper message (Telegram among its networks), mail or other action failed and waits
  for you again, or it is not certain that it went out. The event carries the request's id, action type, outcome, attempt and time,
  never a text, name or recipient. Clients poll for it, a poll goes on where the last one stopped even after a restart, and nothing
  changes for clients without events. There is nothing to set up on the server. It needs MCP protocol 2026-07-28.

- **The activity log is signed, and you can download it (fork).** Each entry now carries its index, and at most once an hour the
  server signs a checkpoint of the whole log: a short note with the log's size and its root hash (C2SP `tlog-checkpoint`, Ed25519).
  Settings › Activity log › Proof shows the public key to copy and keep somewhere else, when the last checkpoint was made, and
  Download log, which asks you to confirm and shows up in Activity. `dev/verify_log.py` checks a download on any computer: every
  entry, every checkpoint, and a checkpoint you kept from before, also after old entries were pruned. If the log is changed after a
  checkpoint, the server signs nothing more, Settings says so with the entry that differs, and only you can start a new log tree.
  Under Notices, a receiver can also get the checkpoints ("Log checkpoints", off by default), the outside copy that makes a
  rewrite visible. `icloud_check_health` names the key. The key itself never leaves the server's data folder.

- **A versioned contract for service plugins (fork).** Plugins import from `icloud_mcp.plugin_api` and say which version they were
  written for (`api=1`). A plugin written for another version is not loaded; Connect a service names it and says why. Every part
  of a plugin now gets its own view (`PluginContext`): its own settings, its own secrets and the link to a request, nothing else of
  the server. Beeper's settings left the core's configuration; the names in `.env` stay the same, so nothing changes for whoever
  runs the server. The gateway keys are read apart from the other plugin values and never shown. An entry added to Beeper's list on
  request works through the plugin's own values, and any other plugin's requestable list works the same way.

- **The side list shows what needs you (fork).** "Waiting by kind" counted every request type on its own line and did nothing
  when tapped. In its place, "Needs you" has All waiting, Ends within 2 h and Take a close look (a warning, a missing file, a
  group chat, a request that cannot be approved yet), then "Asked by" with one line per agent. Each line filters the list on Home
  and stays chosen while the page refreshes; a line with nothing in it is left out. On a phone the same filters are chips above
  the list. A request you open from a notification or a link shows even when the filter leaves it out. The side list also scrolls
  now when it is taller than the window, instead of squeezing Home, Activity and Settings into each other. `/state` reports the
  counts as `needs` in place of `kinds`, with no recipient, title or text.

- **Requests to people you name can go out without waiting (fork).** With `approval_request` and the action `gate.trust`, an
  agent asks for a rule: one kind of request (an invitation, an event update or cancellation, a reply to an invitation, an email)
  to one person by address, for 90 days unless you say otherwise, at most a year. The card shows the kind of request, the person
  and the end date; approving it asks you to confirm with your passkey or password if you signed in more than five minutes ago.
  After that, a request of that kind to that person goes out at once, and the agent hears that it was sent. It sends you no
  notification, and Activity marks it "Without approval" with the rule it used. A request that reaches anyone else still waits.
  So does a mail with an attachment, a request your rules or lists no longer allow, and the 21st request to one person in 24 hours.
  A rule never adds anyone to a list: the person still has to be on Only send to or Only invite. Settings, Safety, Without approval
  lists your rules, how often each was used, and removes one at once. iMessage and Beeper messages always wait.

- **An .eml file can be attached (fork).** `mail_send_message` with an attachment of type `message/rfc822` failed with
  `'str' object has no attribute 'as_bytes'`. Such a file now goes out as the mail it is, unencoded as RFC 2046 asks, so
  the recipient's mail program can open it, for example as a draft when it carries `X-Unsent: 1`. Any other `message/*`
  type goes out as a plain file. Reading an attached mail that another program wrote base64-encoded now gives its real bytes.

- **An agent can ask you to add someone to a list (fork).** With `approval_request` and the action `gate.allow`, an agent asks
  for one entry on one of four lists: Only send to, Only invite, Who may receive an iMessage, and Beeper's Chats that may be
  written to. The card names the list and the person or chat; for a Beeper chat it shows the chat's name, network and whether it
  is a group, as Beeper reports them. You approve it with Add, without signing in again. The entry is saved in your settings and
  applies at once, with no restart, and the list says "On request" next to it with a link to the card. Every message to that
  person still waits for your approval. An agent cannot ask for `*`, a domain, several entries at once, an entry already covered,
  or an entry on an empty mail or invitation list (empty means anyone there). Removing an entry stays in Settings. The action is
  offered on servers that already have `approval_request`, so a server with only mail, calendar and iMessage gets no new tool.

- **Notices of decisions by webhook (fork).** The server can tell your own systems each time a request an agent queued is
  queued, decided or runs out, so an agent that runs unattended learns the outcome without asking. Add the hosts under Settings,
  Notices, Allowed hosts (`NOTICE_HOSTS`, and `NOTICE_PRIVATE_HOSTS` for one on your own network), restart, then add a receiver's
  https address there. Each notice is signed per Standard Webhooks with a secret the server makes and shows once; it carries the
  request's id, kind, type, status, reason code, whether you edited it, its hash and a cursor for `approval_status(since=...)`,
  never what the request says or who asked. Failed notices are retried for about 7.5 hours, then shown as not delivered, and you
  can send them again. No tool can see or change a receiver. The previous version still starts on the same `DATA_DIR` and sends
  nothing.

- **Agents learn how a request ended with the activity log off (fork).** Every change of a request's status is now recorded in
  the approval store (`approvals.db`), in the same step as the change itself. `approval_status` reads that record, so with
  `AUDIT_LOG=false` an approved, discarded, withdrawn or expired request no longer reads "unknown". With the log on, the answers
  are the same as before; a request discarded with "discard all" on the old `/outbox` page now also names its type.
  `approval_status(since="now")` hands out a new kind of cursor (`e` and a number); cursors from before keep working while the log
  is on. The record holds ids, types, statuses, reason codes and times, never content or who asked. The previous version still
  starts on the same `DATA_DIR`, and what it decides is added to the record at the next start.

- **A mail is an action like the others (fork).** A mail waiting for your approval is now an action of one of three types
  (`mail.send`, `mail.reply`, `mail.forward`) on the same queue as the other actions. The list and the card read "Email reply" with
  "Re: Invoice 2291 · to accounts@example.org" underneath; a forward and a sent draft no longer show as replies. The card keeps
  From with the account, To, Cc, Bcc, the folded quote, the files with their preview and "Choose file" for a missing one, and
  says which mail a reply answers. Edit now changes the subject, To, Cc and Bcc as well as the text; someone you type in who is not
  on your list may get that mail only, and the recipient limit always holds. Files are kept apart from the request, so a large
  file or a long mail fits. Held mail moves over once at the first start with its ids and a new hash, logged as
  `approval.migrated`; links to `#/item/mail:…` still open it. The mail tools, `approval_status` (still kind "mail", now with the
  type) and `approval_withdraw` answer as before. One queue now holds every kind, so `OUTBOX_MAX` counts mail and the other
  actions together, and its default rises from 20 to 50. `python -m icloud_mcp.gate.export_queue` writes waiting mail back to `outbox.json` for a rollback.

- **Mail approvals keep their state (fork).** A mail waiting for your approval now waits in the approval store (`approvals.db`);
  `outbox.json` is read in once at the first start, with ids, hashes and everything else unchanged. Approving sends exactly the
  version you looked at: if a file was added or the text changed in between, nothing is sent and it waits for another look.
  `SEND_ALLOWLIST`, `MAX_RECIPIENTS` and `ALLOW_SEND` are checked again, and a mail they no longer allow ends there. If the mail
  server could not be reached, refused the sign-in, the sender or every recipient, or refused the message, it waits again. If the
  connection dropped or timed out while the message was being handed over, it reads "unclear" and is never sent again. Before,
  any error put it back to be approved again, so it could go out twice. A recipient the server refused while it took the others
  is named in the note instead of being listed as sent to. A saved draft whose mail was already decided is not queued a second
  time, also months later. Editing a mail's text makes a version, as for other requests. `python -m icloud_mcp.gate.export_queue`
  writes waiting mail back to `outbox.json` for a rollback.

- **A calendar change is an action like the others (fork).** A held calendar change is now an action of one of five types
  (`calendar.invite`, `.update`, `.delete`, `.cancel`, `.reply`) on the same queue as the connector's actions. The list and the
  card read „Invitation“ with „Autumn fair · to jana@example.org“ underneath, like an iMessage; When, Calendar and Where stay as
  rows, and the note is the type's own („… emails an invitation to the guests“). An empty description shows no empty box. Each
  type has its own line under „Waiting by kind“. Editing the description makes a version, as for other actions. Held changes move
  over once at the first start with their ids and a new hash, logged as `approval.migrated`; older links to `#/item/calendar:…`
  still open them. `python -m icloud_mcp.gate.export_queue` writes waiting calendar changes back to `calendar-outbox.json` in the
  form the previous version reads, for a rollback; a rollback of iMessages now starts too. The calendar tools answer as before,
  with `approve_at` naming the new link.

- **Calendar approvals keep their state (fork).** A calendar change that would email people now waits in the approval store
  (`approvals.db`); `calendar-outbox.json` is read in once at the first start, with ids and hashes unchanged. Approving checks
  `INVITE_ALLOWLIST` and `MAX_ATTENDEES` again and reads the event once more before writing. An event that changed or is gone ends
  the request, and so does a guest your list no longer allows; nothing is written then. If iCloud could not be reached, it waits
  again. If the write may have reached iCloud without a clear answer, it reads „unclear“ and is never written again, so nobody
  gets the same invitation twice (before, any error put it back to be approved again). The card shows the whole description, and
  a sent change says iCloud was asked to email the guests, since the server cannot see whether the mail arrived.
  `python -m icloud_mcp.gate.export_queue` writes waiting calendar changes back to `calendar-outbox.json` for a rollback.

- **An iMessage is an action like the others (fork).** A waiting iMessage is now an action of type `imessage.send` on the same
  queue as the connector's actions. The list reads „iMessage“ with „to Weekend hike“ underneath, like a mail; the Group tag, the
  chat bubble and „Send anyway…“ for a group stay, and the server now insists on that second confirmation too. Activity names the
  chat a message went to. Waiting iMessages move over once at the first start with their ids and a new hash, logged as
  `approval.migrated`; older links to `#/item/imessage:…` still open them. Without the dashboard, `/outbox` shows them with every
  other action. `python -m icloud_mcp.gate.export_queue` writes waiting iMessages back to `imessage-outbox.json` in the form the
  previous version reads, for a rollback. Agents see no change.

- **iMessage approvals keep their state (fork).** A waiting iMessage now lives in the approval store (`approvals.db`) like the
  connector's actions; `imessage-outbox.json` is read in once at the first start, with ids and hashes unchanged. What becomes of an
  approval is now always clear: if the Mac never got it, it waits again; if it may have gone out, it reads „unclear“ and is never
  sent again (before, a Mac error after Approve could lose the message while the card said it still waited); a conversation that
  is gone or no longer allowed ends without sending. If people joined or left a group since you looked, nothing is sent and the
  message waits again with the new members marked. Editing the text makes a version, as for actions. A server stopped while
  sending marks the message unclear at the next start. `python -m icloud_mcp.gate.export_queue` writes waiting iMessages back to
  `imessage-outbox.json` for a rollback.

- **Change every field before you approve (fork).** An action from the connector file can mark fields as editable
  (`editable_fields`). „Edit“ then opens one form with those fields and the text, and the save is one new version. Someone you type
  in yourself who is not on your list is allowed for that request only; your list does not change, and your assistant still cannot
  reach them. Mail, iMessage and calendar keep their text editor until they move to the new store.

- **One list of every account, and archiving chats (fork).** `icloud_list_accounts` lists every account of the server in one call:
  the mail, calendar and contacts accounts (provider, address, areas, which area each is the default of, read only) and every chat
  channel with what agents can do there and its accounts (for Beeper: network, your name there and the account id, read with the
  read key). It never returns a password, key, server or sign-in name, or a chat network's address or number. `messages_archive_chat`
  archives a chat or brings it back (`archived: false`). It takes effect at once, without approval, because it is reversible and
  reaches nobody; each call is in Activity with the channel and the result, never the chat's name. It is offered only while a
  plugin's chats are read here and the server is not read only, and a chat you keep from agents (hidden, outside "only these
  chats", a service sender) cannot be archived. Beeper archives with the execution key, so the gateway has to grant `archive_chat`
  to that key; the read key still cannot change anything. Plugins bring both through two optional hooks (`agent_accounts`,
  `MessagesCapability.archive`).

- **Beeper reading with a maximum age works (fork).** Beeper takes times only as UTC with Z (`2026-10-13T12:12:23.000Z`) and
  answered the age limit, sent with an offset, with 400 Invalid input, so `messages_list_chats` failed as soon as
  `BEEPER_MAX_AGE_DAYS` was above 0. Every time sent to Beeper (`lastActivityAfter`, `dateAfter`, `dateBefore`) now goes out in that
  form: the age limit, a time with an offset, and a bare date or a time without offset as local time, as the chat tools describe
  it. A `since` or `before` that does not read is refused before Beeper is asked.

- **Beeper reading, checked against the live gateway (fork).** Search hits read Beeper's real answer: the day heading
  `Today (YYYY-MM-DD)` as well as `YYYY-MM-DD (Weekday)`, times in UTC, and the link `/open/<chat>/<sort key>`, so a hit's
  `message_id` is `sortkey:<n>` (Beeper's search names no message id). Links in formatted messages keep their address
  ("the list (https://…)") instead of losing it.

- **Find servers (fork).** The form for another provider has "Find servers": from the email address it looks up IMAP and SMTP
  the way Thunderbird does (the provider's own autoconfig file, its `.well-known` address, Thunderbird's provider database with
  the domain only, the domain's MX host), then DNS SRV records (RFC 6186, RFC 8314), and CalDAV and CardDAV through RFC 6764
  (`caldav.discovery`, TLS and same-domain only). It takes only encrypted servers whose port matches how this server connects,
  asks only public hosts, says so when a provider allows only its own login page (OAuth2), and saves nothing: the fields are
  filled in for review, and Check and connect signs in as before. `dnspython` (already pulled in by `caldav`) is now a direct
  dependency.

- **Your assistant can read Beeper chats (fork).** `messages_list_chats`, `messages_read_chat` and `messages_search` now cover
  `beeper:` chats when you turn on Settings › Beeper › Reading › Read chats (`BEEPER_READ_CHATS`, off by default). Everything is
  read live through the gateway with the read key (`search_chats`, `get_chat`, `list_messages`, `search_messages` on
  `BEEPER_READ_SERVER`); nothing is stored. The filters are the iMessage ones: hidden chats (`BEEPER_HIDDEN_CHATS`), only these
  chats (`BEEPER_VISIBLE_CHATS`), a maximum age (`BEEPER_MAX_AGE_DAYS`, 0 = everything) and service senders hidden
  (`BEEPER_HIDE_SHORT_CODES`, on; a one-to-one chat named by a number under nine digits). Hidden chats and Only these chats use the
  same chat picker as Who it may write to. Every answer carries the notice that the texts are other people's. Each read writes one
  log line with the tool, the backend, a hash of the filters, the count and the result, never a title, chat id, name or text.
  Formatting in Beeper's text is turned into plain text; attachments, reactions and edits are not shown.

- **Who Beeper may write to, by name (fork).** Settings › Beeper › Sending shows the chats on the list by name, the networks
  ("1 of 2") and a Group chats switch. "Who it may write to" lists each chat with its network, one person or group with its size,
  and the last message, read live with the read key; a chat Beeper no longer knows says "Chat not found" and can be removed.
  "Add a chat" searches your chats by name or shows the recent ones; a group asks once more ("A message there reaches all N
  people.") and turns group chats on. "Any chat" is a switch below the list. Reading is shown greyed as planned. Three rules,
  checked when a request is queued and again when it is approved: the list (`BEEPER_SEND_ALLOWLIST`, `*` now covers single chats
  only), the networks (`BEEPER_SEND_NETWORKS`, default all) and group chats (`BEEPER_SEND_GROUPS`, default off; a group must be on
  the list by its id). Lists of single chats keep working unchanged. The picker is core UI on the plugin contract (search, resolve,
  networks, the three keys); Beeper supplies it. The read tools are named after the gateway's server entry, `BEEPER_READ_SERVER`
  (e.g. `beeper_alex`); `BEEPER_ACCOUNTS_TOOL` still wins where it is set. The read key reads and never sends.

- **Service plugins (fork).** Services are now plugins of one kind (`icloud_mcp.plugins`), found through the Python entry point
  group `icloud_mcp.plugins`. A plugin declares its name, status line, limits, how it is connected, its settings as data, secrets,
  a health check, what its page lists and its capabilities (`messages` now; `mail`, `calendar` and `contacts` as interfaces).
  Beeper is the first plugin and moved to `icloud_mcp/plugins/beeper`; `icloud_mcp.beeper` still imports. Settings, the service
  page, Connect a service, the chat tools, the approval of a send and icloud_check_health handle any plugin from its data. The
  chat tools (`messages_list_chats`, `messages_read_chat`, `messages_search`) now exist whenever any channel can be read, not
  only with iMessage. Nothing changes for the owner: same tools, same `BEEPER_*` settings, same pages. A plugin can add rules
  beyond the allowlist (`policy`), checked when a request is queued and again when it is approved.

- **Home, reworked (fork).** With nothing waiting, a wide screen shows Home in one column instead of an empty right half;
  when something waits, the request still opens beside the list. "1 request was withdrawn by your assistant." becomes a section
  "Taken back by your assistant" with one row per request withdrawn in the last 24 hours: title, kind and first recipient, time,
  the reason the assistant chose and "Nothing was sent.". Tapping a row opens that entry in Activity. `/dashboard/api/today`
  returns these rows in `withdrawn` (it returned timestamps), and the `approval.withdrawn` log line now keeps the first
  recipient of a mail or an invitation, as `approval.sent` does; never the text. "Sent today" names the recipient too.
- **Side list (fork).** The app's name is "Sendgate" in plain text (a working title; the page title, manifest and OAuth page keep
  "iCloud connector"), without the letter tile. The box at the bottom (Live, host name, Mac helper) is gone: Home shows "Live",
  the iCloud page shows the Mac helper.
- **Updates show on a normal reload (fork).** Every dashboard module is now imported with the same `?v=` as `app.js`; the server
  adds it when it serves a module. Before, a browser could keep an older `settings.js` or `services.js` until a reload without
  cache.
- **Beeper's page says that it is loading (fork)** while the gateway answers, instead of staying blank for a few seconds.

- **Settings by connected service (fork).** Settings has two parts. General holds Sign-in and security, Safety, and Activity
  and server. Connected services lists each service with its address (iCloud, another email and calendar provider, Beeper with
  its number of networks), followed by "Connect a service". The Accounts page, the iCloud and Your Mac sections and "Account and
  server" are gone, and so are the pills and the "Set in the server's environment" line on every row. Each service has one page.
  iCloud and another provider show what they are used for (mail, calendar, contacts; turning one on moves the area there from
  the service that had it), the settings of those areas, the servers (another provider), the password, read only and
  Disconnect. A service whose last area is turned off stays connected. Only the iCloud page has "Through your Mac" (the Mac
  helper, reminders, notes, iCloud Drive, Maps, Health, iMessage). The Mail page also holds the sender (from address, name,
  signature), and "Calendars your assistant sees" moved from /setup to the calendar service's page. The Beeper page lists each
  network with your name there (the account ID opens on tap) and shows that sending needs your approval, who the assistant may
  write to (`BEEPER_SEND_ALLOWLIST`, which no page showed before) and that reading chats is not built yet.
- **Connect a service in the dashboard, in English (fork).** The /setup assistant moved into Settings and uses the same Ionic
  look. It offers iCloud and "Other email & calendar" (IMAP, SMTP, CalDAV, CardDAV), each with a status line ("Available");
  Beeper is shown as set up by whoever runs the server. In the form for another provider, "Provider" (Custom, WEB.DE, Gmail)
  only fills in the servers, which stay editable under "Advanced server settings". Each service page names its limits in one
  sentence: iCloud's reminders, notes, iCloud Drive and iMessage only through your Mac while it is on; no reminders or notes
  with another provider. Connecting, changing and disconnecting need the dashboard sign-in and, on the same request, the owner's identity
  from Tailscale or Cloudflare Access, as /setup did. Every change is checked with the provider before it is saved, then the
  server restarts. Saving drops `ENABLE_MAIL`, `ENABLE_CALENDAR` and `ENABLE_CONTACTS` from the dashboard's own settings, so the
  connected services decide which areas are on. `/setup` now leads to `/dashboard#/connect`; the replaced app-password route
  `/dashboard/api/settings/accounts/app-password` is gone (the iCloud page's "Replace" goes through
  `/dashboard/api/accounts/<id>/change`).
- **Only two providers (fork).** WEB.DE and Gmail are no longer providers of their own, only server presets for "Other email &
  calendar". An `accounts.json` that still names `webde` or `gmail`
  reads as "other" with the servers those presets used, so the server signs in where it always did; the dashboard lists such an
  account as "Other email & calendar" signed in with a password, and a waiting mail from it names no provider.

- **Beeper's networks in Settings › Accounts (fork).** With `BEEPER_READ_KEY` set (a gateway key that may call Beeper's
  `get_accounts`; `BEEPER_ACCOUNTS_TOOL` names the tool, default `beeper-get_accounts`), the list shows each network Beeper is
  signed in to, with your name there and Beeper's account id, below the accounts of the setup assistant. Without the key, or when
  the gateway does not answer, one row "Beeper" says why. The answer is kept in memory for three minutes; addresses and phone
  numbers in it are never read. The key is masked in errors like `BEEPER_EXEC_KEY`. The page's texts no longer mention Cloudflare
  Access and say who changes which account. "Waiting by kind" and the tags on waiting requests name a Beeper request "Beeper"
  instead of "external", and a request of a type the server no longer has "Other"; `/dashboard/api/state` counts them as
  `external:<badge>`.

- **One set of tools for chats on every channel (fork). The old names are gone.** `messages_list_chats` (filters `account`, `type`,
  `unread`, `query`, `since`, `limit`), `messages_read_chat` (`chat_id`, `limit`, `cursor`), `messages_search` (`query`, `account`,
  `chat_id`, `since`, `before`, `limit`) and `messages_send_request` (`text`, `chat_id`, `handle`, `reply_to`, `request_id`)
  replace `imessage_list_chats`, `imessage_read_chat`, `imessage_search_messages`, `imessage_send_message` and
  `beeper_send_request`. A chat id starts with its channel, `imessage:…` or `beeper:…`; an id without a known prefix is refused,
  and paging is a `cursor` taken from `next_cursor`. Clients and skills that call the old names must change them (table below).
  The tools exist under the same settings as before: `ENABLE_IMESSAGE` for the three that read, `IMESSAGE_ALLOW_SEND` (with
  `ENABLE_IMESSAGE`) and `BEEPER_GATEWAY_URL` with `BEEPER_EXEC_KEY` for the one that writes, which is there when either is on.
  The `IMESSAGE_*` and `BEEPER_*` settings steer them as they steered the old tools (hidden chats, "only these chats", maximum age,
  service senders, the label on your own assistant's thread, the send lists), and the hub applies the reading lists to every
  channel, so they will hold for one added later. `messages_send_request` sends by the prefix of `chat_id`: `imessage:` goes to the
  iMessage approval, `beeper:` to the Beeper approval. Both keep their queue files, cards, hashes, statuses, log lines and push
  texts; a test compares what is stored with what the old tools stored. `handle` (a new iMessage conversation by address) is for
  iMessage only, and `chat_id` and `handle` must not come together. `reply_to` and `request_id` are for Beeper chats: an iMessage
  request that carries either is refused. The one line in the activity log that changes is the `tool.queued` line, which names the
  new tool. Titles are other people's text, like messages: they count towards `safety_warnings`. Archived chats are not listed
  yet, and Beeper chats cannot be read yet. Nothing is stored and reading is still not logged; a test checks that no title, chat id
  or text reaches the activity log or the server log. In `TOOLS`, `messages` is a new area and `imessage` stays valid and means the
  same tools; an old tool name in `TOOLS` is accepted with a warning and means the tool that replaced it. A `TOOLS=beeper` setting now
  matches no tool (the diagnostics stay), because the area had one tool and it is gone. The served instructions and the tool map
  name the new tools. `docs/DESIGN.md` has a Messages section.

  | Before | Now |
  | --- | --- |
  | `imessage_list_chats(query, limit, since, include_archived)` | `messages_list_chats(account, type, unread, query, since, limit)`; no archived chats yet |
  | `imessage_read_chat(chat_id, limit, before_id, since)` | `messages_read_chat(chat_id, limit, cursor)`; `chat_id` has the prefix; `before_id` is `cursor` (from `next_cursor`, was `older_before_id`); no `since` |
  | `imessage_search_messages(query, chat_id, limit, since, before)` | `messages_search(query, account, chat_id, since, before, limit)`; `chat_id` has the prefix |
  | `imessage_send_message(text, chat_id, handle)` | `messages_send_request(text, chat_id, handle)`; `chat_id` has the prefix `imessage:` |
  | `beeper_send_request(chat_id, text, reply_to, request_id)` | `messages_send_request(chat_id="beeper:<id>", text, reply_to, request_id)` |
  | In results: `name`, `group` | `title`, `type` (`single` or `group`) |
  | In results: `last_message_at`, `rowid`, `older_before_id`, `reply_to_rowid` | `last_at`, `message_id`, `next_cursor`, `reply_to` |
  | In results: `matches[].chat_name`, `matches[].group` | `matches[].chat_title`, `matches[].type` |
- **Beeper messages after your approval (fork).** With `BEEPER_GATEWAY_URL` and `BEEPER_EXEC_KEY` set, a new tool
  `messages_send_request` asks you to approve a message on any network behind Beeper, with `chat_id` as `beeper:` and the id Beeper gives. Nothing is sent when it is called. The card
  shows the chat as Beeper describes it (title, network, group or single), the server asks Beeper again just before it sends and
  stops when the chat changed, and the send goes through the gateway with a key of its own, so the server holds no Beeper token.
  `failed` (the gateway never took the call) puts the request back; anything after the call left is `unclear` and never repeated.
  The chats it may reach are a list of ids, `BEEPER_SEND_ALLOWLIST` (empty means nobody, `*` any chat), editable on the dashboard.
  A `*` in the owner's list of a type now allows every recipient; each server builds its own copy of the action registry. Off
  unless both settings are present, and then nothing else about the server changes.
- **Approvals can carry more kinds of action (fork, preparation only).** `actions.py` holds a registry of action types: how a
  request looks on the card, its parameters as a JSON Schema (checked with `jsonschema`, which `mcp` already requires and is now
  listed as a dependency), which parameter is the text the owner may edit, whom it reaches, and an executor that does the work.
  `external.py` turns the registered types into one more approval source, `external`, with its own queue file
  (`external-outbox.json`). The dashboard, editing, discarding, expiry, `approval_status` and `approval_withdraw` handle it with the
  code they already have; `approval_status` records of these requests add `action_type`, and the log lines carry it too. A
  request is only handed on when the owner approves: `sent` is done, `failed` (the other side never got it) puts it back in the
  queue, `unclear` (or an executor that raises) is never repeated and reads `unclear`. Whom a request may reach is the owner's
  list, checked when it is queued and again when it is approved. Nothing registers a type yet and nothing outside the tests
  calls `queue_external`, so a server without a registered type is unchanged: same tools, routes, pages, queue files and log
  lines, which `tests/test_hub_golden.py` pins for mail, calendar and iMessage. Not in this change: an HTTP input, a tool for
  agents, webhooks, `account` on a request, a reason or `changes_requested` on the card. `docs/DESIGN.md` has a Hub section.
- **The accounts file can hold several accounts per area (fork, preparation only).** `accounts.json` is now version 2: every
  account has a random id and a sign-in kind (`auth`, `app_password`; `oauth` is reserved and does nothing), and `defaults` names
  the account each area runs with. A file from before is read as version 2 in memory and rewritten only when you save on /setup;
  no copy is made, and the server runs with exactly the settings it had. Older servers still read a version 2 file. /setup still
  offers one account per area. Saving refuses a model with duplicate ids or a default that does not hold its area. The dashboard's
  account list says which account is the default of an area, but only where an area has more than one. `settings_for_account`
  builds the settings of one account by id for the optional `account` argument a later change will add; no tool uses it yet.
  Not in this change: that argument, the outbox, approval, OAuth, a second mailbox in use. `docs/DESIGN.md` says how they would attach.
- **An agent can take back its own waiting request (fork).** `approval_withdraw(id, reason)` removes a request that still waits,
  for mail, iMessage and calendar alike, by claiming it from its queue the way a discard does, so it and an Approve on the
  dashboard cannot both win. `reason` is `mistake`, `duplicate`, `superseded` or `no_longer_needed` (the default), never free text.
  Success answers `{id, withdrawn: true, status: "withdrawn"}`. A request that was already approved, discarded, expired or unknown
  answers `{id, withdrawn: false, status}` with the status `approval_status` gives it, and never anything that reads as success.
  The log gets `approval.withdrawn` by the actor `assistant` with `kind`, `outbox_id`, `reason` and the title, no text, and
  no second `tool.*` line. `approval_status` gains the status `withdrawn` (also in `since`); `edited` reads as before. Nothing
  is pushed and there is no rate limit yet. The tool stays with `TOOLS` presets and `essential`, refuses while the server is
  paused. Like `approval_status`, its name is an exception to `area_verb_noun`.
  A queued request now carries `requested_by`, the name the queueing client gave itself in its handshake or, on a stateless server (the default, which keeps no handshake), the name its app registered under (empty when there is neither),
  and only that client may take it back; an entry with no label can be taken back by any client. The label guards against mix-ups
  between two assistants. It is not a security boundary: a client cannot prove who it is. Home and the request show it as "from …".
  Home mentions for 24 hours that your assistant took requests back, as a quiet line that goes away by itself, and Activity
  shows "Your assistant withdrew …" with a "Withdrawn" tag, the reason in words and no text; the Approvals filter counts it.
- **Tool texts no longer say the owner password is the only way to approve (fork).** The queued-mail notice and the rules agents
  read now say that only the owner approves or discards, on the dashboard with their own sign-in (the password is the
  fallback), and how to take back a mistake: `approval_withdraw`, then ask the owner before queueing a corrected version or the
  same text again. The cap on the served instructions went from 10,500 to 10,800 characters and the tool list budget from
  182,500 to 185,300 bytes for it. Not in this change: several versions of one request, `replaces` and `changes_requested`.
- **`approval_status` says whether the owner edited the text (fork).** `edited` was always false; it is now true when the owner
  changed the text of a request and has not brought the agent's text back. A waiting request is edited when its queue entry
  still holds the text the agent asked for; one that has ended is edited when the newest of its `approval.edited` and
  `approval.edit_undone` log entries is the first, whether it was sent, discarded, expired or unclear. `unknown` stays false.
  The `since` list shows it the same way. Edit entries still end nothing and never move the cursor, and the answer holds
  no text. Typing the agent's wording back by hand now counts as bringing it back (`approval.edit_undone` in the log, as
  "Bring it back" already did), so a waiting and a sent answer agree.
- **A new look, and edit before you send (fork).** The dashboard follows the system's light or dark with one accent and bold
  sans titles. Today is now Home, with the count waiting by kind and a pause button in the side list on wide screens, and
  Settings brings its own list there. A request shows the message as it goes out, a warning for a group conversation, and
  how a send went: sending, sent, not sure (Messages did not confirm it; nothing is sent again) or not sent and still
  waiting. "Edit text" changes only the words of a mail (without an HTML part), an iMessage or an event's description
  (`PUT /dashboard/api/items/{key}/text`); the text the agent asked for stays under it, and "Bring it back" restores it.
  The log records that a text was edited, never the text. Settings lists the connected accounts, read only, and links to
  `/setup`.
- **An agent can ask what became of a request it queued (fork).** `approval_status` takes the `outbox_id` from a
  `queued_for_owner_approval` result and answers `waiting`, `sent`, `discarded`, `expired`, `unclear` or `unknown`, with the kind
  and a time and never the text, subject, names or recipients. An agent that heard nothing no longer has to choose between
  waiting and sending a second copy. With `since` it lists what was decided after a cursor, which is the hash of an entry in the
  activity log (`now` starts one). `unclear` means it may have gone out: Messages did not confirm an iMessage, or the release
  failed after the entry had left the queue. `unknown` means the id is neither waiting nor in the log (too old, never queued
  here, or `AUDIT_LOG=false`). The tool stays with the `TOOLS` presets and answers while the server is paused, and the tools
  that queue point to it. Its name is the one exception to `area_verb_noun`. Three changes to the activity log carry it:
  approval entries (`approval.sent`, `approval.discarded`, `approval.failed`, from the dashboard and from `/outbox`) now hold the
  `outbox_id`; an entry that runs out of time unanswered writes `approval.expired` instead of vanishing, also when it ran out
  while the server was down; and an iMessage that Messages did not confirm or reported as not delivered is marked with
  `delivery` on its `approval.sent` entry. `/outbox` now also logs a failed release as `approval.failed`.
- **The dashboard is an app (fork).** `/dashboard` is now an Ionic Core app with three tabs, Today, Activity and Settings,
  that talks to a JSON API under `/dashboard/api`. A request opens with its message, its attachments in a preview and,
  when a file is missing, the place to add it. Settings shows each area once, splits iCloud from the areas that work
  through the Mac and says whether the Mac helper is online. The old pages are gone; their addresses lead into the app,
  and tools now link one request as `approve_at`: `/dashboard#/item/<kind>:<id>`. Ionic is vendored under
  `static/vendor`; the rules for the look are in `docs/DESIGN.md`.
- **Push notes (fork).** A device can get a note when something waits for approval or a waiting mail got its file. The
  note says only what kind of item waits and is encrypted for the device (RFC 8291) and signed with the server's own
  VAPID key, both in `DATA_DIR/push.json`.

- **A mail can wait for a file.** An attachment with only a `filename` and no `content_base64` makes the mail wait for that
  file, also with `SEND_REQUIRES_APPROVAL=false`. The tool result gives the owner a link to `/dashboard/attach/<id>`, where
  they drop or choose the file and send the mail, and gives the agent an `upload_url` per file, so an agent with a shell can
  send the raw bytes with `curl -T`. The file goes into the stored message, which gets a new hash: the owner approves what
  actually goes out. `PUT /files/<token>` sits outside `/dashboard`, so a sign-in proxy in front of the server has to let
  that path through; the token is its only key. Needs the dashboard. A client that opens links itself (URL elicitation,
  MCP 2026-07-28) shows the owner the attach page directly; its retry gets the first answer and queues nothing twice. Until
  the mail goes out, the owner can replace an added file there or remove it, which puts the empty slot back and locks Send
  again. The agent's upload link stays used up, so only the owner adds the next file.
  `FILE_TOKEN_PREFIX` starts every upload link with a name of your choice (`/files/<prefix>.<token>`), so one proxy in
  front of several of these servers can send each upload to the right one by its path.
- **Optional owner sign-in through Cloudflare Access on `/outbox`.** Behind an Access application that already signs the
  owner in (for example a passkey through an OIDC provider), the outbox no longer asks for the owner password a second
  time. Set `OWNER_ACCESS_TEAM_DOMAIN`, `OWNER_ACCESS_AUD` and `OWNER_ACCESS_EMAILS`; the page then verifies the signed
  `Cf-Access-Jwt-Assertion` token (RS256 against the team keys, audience, issuer, expiry, email) and shows the queue.
  Without a valid token the password form appears as before. Off unless all three are set; `pyjwt[crypto]` is now a
  direct dependency (it was already installed through `mcp`).

## 0.14.1

- **The server.json description fits the MCP Registry again.** The 0.14.0 description named every area and ran to 130 characters, over the registry's 100-character limit, so the registry refused the 0.14.0 publish and kept 0.13.0 as its latest. The description now names the same areas within the limit. Nothing else changes: 0.14.1 is 0.14.0 with this fix.

## 0.14.0

- **Calendar speaks .ics both ways.** `calendar_export_events` writes one or all calendars in a date range to a single iCalendar document, the events as stored (a series stays a series, with its rule and exceptions). `calendar_import_events` brings an .ics file in the way this repo handles anything that cannot be undone: the first call only previews — every event, which are already on the target calendar under the same uid (skipped, so a second import of the same file adds nothing), and how many guests each event would lose — and the import happens on a second, confirming call. Guests and the organizer are never carried over, so importing never sends an invitation.

- **Photos can write now — behind a switch that is off by default.** With `ENABLE_PHOTOS_WRITE=true` (on top of `ENABLE_PHOTOS`) the server registers five more tools: `photos_set_favorite`, `photos_create_album`, `photos_add_to_album`, `photos_remove_from_album` and `photos_trash_photo`. Trashing follows the two-call pattern of every permanent delete here: a preview, then a confirm token bound to the photo's file name and date; the photo lands in Recently Deleted. Without the switch nothing that changes the library is registered, and `READ_ONLY` removes the write tools like any other write. The PhotoKit program already held read-write authorization; the new operations need helper 0.9.11.

- **Workouts survive the full Health export.** Importing the Health app's own export (`health.py import`) used to throw its Workout elements away; it now keeps each one — activity, start, duration, energy burned and distance — in the store on the Mac, and the new `health_list_workouts` tool lists them, filtered by date range and activity. The Shortcut's daily exports never carried workouts, so the list is empty until a full export has been imported. Mac helper 0.9.11.

- **The direct-send tradeoff is now stated where the settings live.** The README security section, the settings table and .env.example say plainly that turning off send approval (mail, iMessage or calendar invites) means a prompt-injected agent can send in a single call with no human check (injection = send), and that safety screening is advisory only: it warns, it never blocks.
- **The Docker build now installs exactly what was reviewed.** Runtime and passkey dependencies are pinned with hashes in requirements.lock (generated by pip-compile from pyproject.toml), the Dockerfile installs them with --require-hashes from a base image pinned by digest, the compose file pins the cloudflared image by digest, and CI runs pip-audit against the lockfile.

- Hardening batch from the security audit: the publish workflow verifies the mcp-publisher tarball against the checksum published with the release instead of piping a download into tar; mail attachments and the helper's note and reminder attachment paths refuse an oversized base64 string on its length before decoding anything; the Photos helper asks PhotoKit for a preview-sized rendition and streams full originals to a file with a running byte count, so an oversized original is never held in memory in full; mail and calendar extraction caps how many events and JSON-LD nodes it walks, and how deep, before it starts; the server's own access log is off, so pending ids in query strings are never written to a log; reminder attachment file names that are exactly "." or ".." are refused, since they would stage outside the helper's private directory.
- **READ_ONLY now means it everywhere.** health_refresh_data was annotated as a read, but it runs a
  command on the Mac and stores the export that comes back, so a read-only server could still make the
  Mac do work and write files. It is annotated as the write it is and, like the other writes, is not
  registered under READ_ONLY; the instructions no longer point at it there either. The dashboard
  settings pages also escaped READ_ONLY: they now render view-only under it, saving, resetting and
  restarting to apply settings are refused, whatever DASHBOARD_SETTINGS says.
- **A stranger guessing the owner password can no longer lock the owner out.** Failed password sign-ins
  were counted in one global budget across the connect page, the outbox and the dashboard, so ten wrong
  guesses from anywhere refused the owner's own correct password everywhere for 15 minutes. Failures are
  now counted per source address (the tunnel's client header when there is one, else the peer address):
  a locked-out source locks only itself out, and the correct password from anywhere else still works.
  Passkey sign-in was never counted and is unchanged.

- **Deleting one thing now takes the same two calls as deleting a folder or a list.** `reminders_delete_reminder`,
  `reminders_delete_smart_list`, `reminders_delete_template`, `contacts_delete_contact` and `calendar_delete_event`
  used to delete on the first call. Each now previews first: the call deletes nothing and returns what would go,
  with a `confirm_token` bound to it (the reminder's title, the contact's name and version, the event's summary);
  the delete only happens on a second call carrying that token, and anything changed since the preview refuses
  it. Mac helper 0.9.10: `reminder_delete` learned the preview itself (and re-checks the title as it deletes),
  because no existing operation could read one reminder back by id.

- **One-click unsubscribe can no longer be DNS-rebound into the local network.** The List-Unsubscribe POST
  resolves the hostname once, checks that every answer is a public address, and pins the connection to a
  checked address (TLS still verifies the original hostname), so a sender whose DNS answers differently for
  the connection cannot steer the request at a private or link-local target.

- **The privacy check is now a gate that reads images and knows personal data.** It scans text and images
  (embedded text plus OCR; an image it cannot OCR fails rather than being skipped), refuses IBANs, mail
  addresses and Dutch mobile numbers that pass their reality checks, and matches a personal-data denylist that
  never lives in this repository — CI reads it from the `PRIVACY_DENYLIST` secret, local runs from the
  gitignored `dev/privacy-denylist.local.txt`. The same check runs as a pre-push hook (`dev/hooks/pre-push`),
  `--self-test` proves it still catches a planted fake canary in a text file and in an image, and CONTRIBUTING
  now states the synthetic-fixtures rule: generated demo data only, never a screenshot or export of a real app
  or library.

- **README accuracy pass, extended after the helper 0.9.6 to 0.9.9 landings.** Every claim audited against the
  merged code, with the tool counts taken from the server itself under each configuration: 126 tools at most
  (50 with no Mac helper areas, 123 with every helper area on including Photos, 2 more for allowlisted
  Shortcuts, and 1 more when iMessage sending is turned on). Reminders has 29 tools and Notes 20; Photos is
  described with its `ENABLE_PHOTOS` gate, its read-only nature and its two stated limits (people's names are
  not exposed to any program, and `keyword` matches file names); Messages has 3 tools by default, sending a
  fourth that is registered only when it is turned on; `TOOLS=essential` is a core of 21 and `TOOLS` accepts
  `photos` as an area; the prompts list includes Catch up on my messages; the test count says over 900; the
  Limits section agrees with the `IMAP_POOL_SIZE` default of 3 and names Photos among the areas that need the
  Mac; the troubleshooting table covers the Photos permission; the `/outbox` note describes the redirect to
  the dashboard that 0.13 made; and the version summary mentions 0.13.

- **Mac helper 0.9.9: Photos, read-only.** Four new tools behind `ENABLE_PHOTOS`: `photos_search_photos` (by date range,
  place, file name, favorites or media type, newest first, optionally inside one album), `photos_list_albums` (the owner's
  albums, the smart albums Photos keeps and folders, each with its count), `photos_get_photo` (one photo's metadata: date,
  place, dimensions, file type and size, the albums holding it) and `photos_get_photo_data` (the image itself,
  base64-encoded, as the original file up to 7 MiB or a `preview` JPEG at most 1024 px on its long side; a larger original
  is refused with its size, never cut short). A new helper program (`bin/photos-cli`, built by the installer from
  `mac-helper/photos/`) does the work through PhotoKit, with an embedded `NSPhotoLibraryUsageDescription` and the bundle id
  `local.icloud-mac-helper.photos`, so the first use asks for Photos access like the Reminders program does; a limited
  grant works too. Read-only means read-only: the program only ever fetches, and neither the helper's nor the server's
  operation table has a Photos write. Two limits are stated rather than hidden: PhotoKit on macOS exposes neither people's
  names nor the keywords typed in the Photos app to any program, so `keyword` matches file names and a `person` search is
  refused with that explanation; and place search reverse-geocodes each located photo's coordinates on the Mac, capped at
  300 photos per search.

- **Mac helper 0.9.8: the rest of Reminders — flagged and Urgent reminders, pinned and Groceries lists, smart
  lists, templates and attachments.** New tools `reminders_update_flagged` and `reminders_update_urgent`
  (the flag and the macOS 26 Urgent state; `reminders_list_reminders` now shows both), `reminders_update_list_pinned`
  and `reminders_update_list_groceries` (a Groceries list files new items under category sections by itself;
  `reminders_list_lists` now shows `pinned`, `groceries` and `grocery_locale`), `reminders_list_smart_lists`,
  `reminders_create_smart_list` (tag, priority and flagged filters, all/any) and `reminders_delete_smart_list`,
  `reminders_list_templates`, `reminders_create_template`, `reminders_create_list_from_template` and
  `reminders_delete_template`, and `reminders_list_attachments` plus `reminders_create_image_attachment` and
  `reminders_create_file_attachment` (an image is stored with its dimensions and shows as a photo; any other
  file — a PDF, a text file, an archive — is stored as a file attachment, typed from its name's extension,
  and the read side lists image, file and audio attachments alike). None of this exists in EventKit, so the writes
  go through the same private ReminderKit bridge as sections (the flagged, urgent-alarm, grocery and attachment
  change-item contexts of a save request; account-level change items for smart lists and templates), guarded so
  an unavailable private API fails the call instead of half-applying it. The state ReminderKit has no fetch for
  (flagged/urgent, pinned/groceries, the smart lists and templates themselves, saved attachments) is read,
  read-only, from Reminders' own store database, the way section memberships already were; a store that cannot
  be opened makes those reads report themselves unavailable, never invented. The routes were cross-checked
  against RemCTL (viticci, MIT), which reaches the same contexts and store columns.

- **Mac helper 0.9.7: reminders lists have sections, and reminders have subtasks.** New tools
  `reminders_list_sections` (each section with the ids of its reminders), `reminders_create_section`,
  `reminders_move_reminder_to_section` (or `section_id`/`section_name` on `reminders_create_reminder`),
  `reminders_list_subtasks` and `reminders_create_subtask`; `reminders_list_reminders` now shows a subtask's
  `parent_id` and, when the Mac can read them, a reminder's `section` and `section_id`. EventKit exposes neither
  feature, so both go through the private ReminderKit bridge the URL field already uses (REMSaveRequest for
  section creation, section membership and subtask creation; the parent's subtask context for reading subtasks),
  guarded so an unavailable private API fails the call with a clear message instead of half-applying it. Saved
  section memberships have no ReminderKit read at all (the change item's memberships are a write-only delta), so
  they are read, read-only, from the membership JSON ReminderKit itself stores on the list's record; when that
  store cannot be opened the sections still list, with `memberships_available: false` and no section shown on
  reminders. A subtask is an ordinary reminder once created, so `reminders_complete_reminder`,
  `reminders_update_reminder` and `reminders_delete_reminder` work on its id unchanged. Sections and subtasks
  were previously documented here as having no API behind them; that was true of EventKit only.
- **Mac helper 0.9.6: notes gain pinning, tags, smart folders and section edits, and a file can be attached.**
  Nine new tools. `notes_create_attachment` attaches a file (up to 7 MiB, its type taken from the filename or
  passed as a UTI) through the notes bridge operation that already existed for the self-test. `notes_update_pin`
  pins or unpins a note, and every `notes_read_note` now also returns `is_pinned` and `tags`, because neither is
  in a note's body and the scripting interface cannot see them. Tags are Notes' hashtags: `notes_append_tag`
  and `notes_delete_tag` add and remove one on a note (creating the tag when it is new), `notes_list_tags`
  lists the library's tags, and `notes_list_notes_by_tag` lists the notes carrying one. A tag lives in a note's
  text as a hashtag attachment in Notes' private data model, so the notes bridge gained operations for all of
  this (`note_meta`, `note_set_pinned`, `note_tag_add`, `note_tag_remove`, `note_tags`, `notes_by_tag`), each
  verified against Notes' own derived tag list before it is reported — including the two awkward cases the
  live tests found: a hashtag Notes has marked for deletion (an unused tag on its way out) does not count as
  the tag, and a body rewrite, whose HTML cannot carry a hashtag, leaves the tag's attachment behind, which
  removal now also clears. `notes_list_smart_folders` lists smart folders with the tags each collects, and
  `notes_create_smart_folder` creates one with the query Notes itself writes for a tag folder
  (`note_smart_folders`, `note_smart_folder_create`). `notes_update_note_section` rewrites or appends to the
  body under one heading only: the note's body is split into its top-level blocks and every block outside the
  section — the heading's own included — is written back byte for byte, so a section edit cannot reformat the
  rest of the note; checklists and attachments inside the section are kept the same way a full Markdown
  rewrite keeps them. The write self-test gained a pin/tag/section round trip.


- **Mac helper 0.9.5: place search returns opening hours.** `maps_search_places` places (and the resolved places in
  `maps_get_travel_time`) now carry `opening_hours` and `open_now` when Apple Maps knows the hours: all seven days,
  Monday first, each with `opens`/`closes` intervals in the place's local time, and `open_now` worked out in the
  place's own time zone. MapKit exposes no public hours property (checked on the macOS 27 SDK), so the Maps program
  reads the hours Apple Maps itself shows from the map item's underlying place data through runtime introspection,
  validates the whole week (seven weekdays, whole-minute intervals within the day, no overlaps) and omits both
  fields entirely when the data is missing or malformed: hours are never guessed, and no other data source is used.

- **Mac helper 0.9.4: note attachments can be read, and edits keep them.** Two new tools: `notes_list_attachments`
  lists a note's attachments in document order (id, name, file name, UTI type, kind — image, pdf, table, gallery,
  drawing, audio, url or file — and size; a gallery's photos are listed under the gallery, each with its own id), and
  `notes_get_attachment` returns one attachment's bytes base64-encoded (up to 7 MiB; a larger one is refused with its
  size). Attachment bytes are not in a note's body and the scripting interface cannot return them, so the helper's
  notes bridge gained three operations for them (`note_attachments`, `note_attachment_data`, and an internal
  `note_attachment_add` the write self-test uses to build its fixture). `notes_append_to_note` and
  `notes_update_note` no longer refuse a note that has attachments: an append keeps the old body verbatim, a
  Markdown rewrite puts each attachment's body block back where the text's `[attachment]` line stands (attachments
  the text does not mention go at the end, as they all do in plain mode), the blocks are counted again in the new
  body with the old body restored when the count falls short, and the helper compares Notes' own attachment list
  before and after — a rewrite that would lose an attachment is undone and reported as not made. An attachment
  embedded inside other content (not on its own line in a Markdown read) still refuses, as does a text with more
  `[attachment]` lines than the note has attachments. The write self-test gained an attachments round trip (add a
  photo and a PDF, list and fetch them, rewrite the body, fetch them again byte for byte).

- **Mac helper 0.9.3: notes have real checklists.** In Markdown mode, checklist lines (`- [ ]` / `- [x]`) now become
  real Notes checklist items instead of being refused, a Markdown read returns their states, and an update that only
  ticks or unticks items changes nothing else in the note. Checklist state lives in Notes' private data model, not in
  the note body, so the helper gains a second small program, `bin/notes-bridge` (built by the installer from `notes/`,
  like the Reminders program), which reads and writes that state through the private NotesShared framework, signed
  with the application-groups entitlement for the Notes store. The Markdown `content_hash` covers the checklist state
  as well as the stored HTML, so a ticked item is a change like any other; plain mode now refuses a note that contains
  a checklist, as it already refused tables, because plain text cannot carry one. A rewrite (a text change, or an
  append) has its checklist items put back by the bridge, and if that fails the old body is restored and the change
  reported as not made. The write self-test gained a checklist round trip.

- **Mac helper 0.9.2: notes take Markdown.** `notes_create_note`, `notes_append_to_note` and `notes_update_note` take
  `format` (`"plain"` by default, unchanged, or `"markdown"`): headings, bulleted and numbered lists, tables, bold,
  italic, strikethrough, code and links become real Notes formatting, and `notes_read_note` with `format="markdown"`
  returns the note as Markdown, without the title line. Checklists are refused: Notes stores them in its private data
  model, not in the note body, and nine HTML markups tried on the Mac all came back as plain lists or text, so no markup
  can create one. In markdown mode the `content_hash` is over the stored HTML, and a note with a table can be rewritten
  because the table round-trips through Markdown; plain mode still refuses tables. Raw HTML in Markdown input is
  escaped, never passed through.

- **Mac helper 0.9.0: reminders can carry a link, tags and a location.** `reminder_create` and `reminder_update` take
  `url` (an http(s) link shown on the reminder; `""` clears it on update), `tags` (single words, stored as #hashtags in
  the notes, which the Reminders app indexes) and a location alarm (`location_latitude` and `location_longitude`,
  `location_title`, `location_radius_meters`, `location_proximity` arrive/leave; `clear_location` removes it on
  update). The list view shows the URL and the location alarm in alerts. Subtasks, flags, assigning a reminder to a
  person and image attachments have no EventKit API behind them, so they are not offered: `EKReminder` has no
  parent/child, flagged, assignee or attachment property, and `EKCalendarItem.attendees` is read-only.

- **Mac helper 0.9.1: the URL field the Reminders app shows now works.** EKCalendarItem.url is not displayed by
  the Mac app (confirmed Apple limitation), so the helper now also writes the URL as a REMURLAttachment through the
  private ReminderKit framework (port of go-eventkit's bridge), guarded so it falls back to EKCalendarItem.url when the
  private API is unavailable. The list view prefers the attachment URL. A diagnostic `reminder_url_attachment`
  operation reads the attachment directly.

- **Review fixes on the 0.9.0 change.** An empty URL is accepted as "clear" and never validated as an address;
  tag dedupe splits on any whitespace, not only spaces; the location radius is clamped to the system maximum.

- **The dashboard works better with a screen reader.** The row arrows are no longer read out, the Overview table has a
  caption and headers, the waiting count is said in words, results and newly arrived requests are announced, focus stays
  in place through live updates, a request chosen on Approvals is scrolled to and focused, and Undo goes away after its
  5 seconds even when a screen reader keeps focus on it.

## 0.13.0

- **Connecting an app works again with the dashboard on.** The styled connect page's `form-action` now lists the
  requesting client's callback origin, so the browser follows the approval redirect instead of silently blocking it
  (clients showed "Request expired"). Only the pending request's own redirect origin is added; an invalid one adds nothing.
- **Mac helper: iMessage works on macOS 14.** The reader no longer fails with `no such column: m.associated_message_emoji`: it checks
  which columns `chat.db` has and reads the emoji column as empty where macOS 14 lacks it (custom-emoji reactions arrived in macOS 15).
- **Mac helper installs on macOS 14.** `install.sh` no longer stops when the Maps program cannot be built (the macOS 14 SDK has no
  `.cycling`; cycling is offered only on macOS 15 and later) and carries on with Reminders, Notes and Drive, and it creates
  `~/Library/LaunchAgents` when it is missing on a fresh account.
- **One interface for the owner.** With the dashboard on (the default) every `/outbox` address redirects to
  `/dashboard/approvals`, and tools return that page as `approve_at`. Approving now always follows the dashboard's sign-in
  rules: with `OWNER_PASSWORD_LOGIN=false` the owner password no longer releases messages on `/outbox`. The page that
  approves a new app connection uses the dashboard's look, and the site root links the dashboard. With `DASHBOARD=false`
  `/outbox` and the old pages stay as they were.
- **Mac helper 0.8.1: iMessage to a conversation Messages no longer shows.** Messages scripts only the conversations it
  currently shows, while chat.db keeps all of them, so a send to an older 1:1 conversation (and
  `--selftest-imessage-send` to your own address) failed with 'Messages does not know that conversation or handle'. For
  a 1:1 conversation the helper now falls back to its one participant over iMessage; a group never does.
- **SMS-only conversations are refused before they are queued.** `imessage_send_message` used to queue a message to a
  conversation that exists only as SMS, and the Mac refused it only after the owner approved it. Now the tool refuses at
  once and names the same person's 1:1 iMessage conversation that the allowlist permits, so the agent can send there.
- **A refresh sent twice keeps the app signed in.** A client that sends the same refresh token again within
  `REFRESH_TOKEN_GRACE_SECONDS` (default 60, 0 = off) gets the pair it was just exchanged for instead of `invalid_grant`,
  only while that pair is valid. Parallel refreshes and retries after a lost response no longer sign an app out. Kept in
  memory only.
- **The owner's dashboard.** `/dashboard` shows what is waiting for approval, what agents changed, the connected apps and
  whether each service answers, on a phone or a computer. It signs in with a passkey (WebAuthn, optional extra `[passkey]`,
  in the Docker image) or the owner password, which `OWNER_PASSWORD_LOGIN=false` turns off once a passkey exists. Sessions
  are stored as hashes; every form carries a CSRF token and must come from the server's own address. `/outbox` still works.
- **Activity log.** Writes by agents, approvals, sign-ins, connected and signed-out apps are recorded in
  `DATA_DIR/audit.jsonl` (names, addresses and subjects, no message bodies, hash-chained, `AUDIT_KEEP_DAYS`, `AUDIT_LOG`).
- **Calendar invitations can wait for approval.** `ALLOW_CALENDAR_INVITES=approve` holds every calendar change that would
  make iCloud email other people on the dashboard. Approving writes exactly the held object with `If-Match` (or
  `If-None-Match` for a new event), so an event changed in the meantime is never overwritten.

- **The dashboard updates itself and installs as an app.** Overview and Approvals pick up new requests within 15 seconds;
  Send and Discard work without reloading, a request can be opened and approved on the Overview, and a discard can be undone
  for 5 seconds; the Overview's separate "Open Approvals" button is gone. Polling does not extend the session. A manifest and a service worker that caches nothing make it
  installable; the stylesheet moved to `static/dashboard.css`.

- **Sign-in noise: summarized, and the owner's passkey sign-in stays.** Failed sign-ins held back by the lock are counted
  and written as one summary line when the ten-minute window ends, even if nothing follows. Sign-in tickets are signed with
  a per-process key instead of being stored, count as used only after a sign-in with the passkey succeeds, and are voided by
  a restart, so challenge floods cannot fill anything or evict the owner's sign-in.

- **Settings in the browser.** The dashboard lists every setting with where its value comes from and can change what the
  server does (areas, mail, invitations, contacts, the Mac helper, read-only, the dashboard). Values go to
  `DATA_DIR/settings.json`, are checked before saving and apply after a restart; weakening protection asks for the owner again.
  Addresses, ports, OAuth redirect hosts, tokens and connections stay in the environment. `DASHBOARD_SETTINGS=view|off`.

## 0.12.1

- **Agents are told which tool is for which job.** The server's instructions now open with a short WHICH TOOL map: one line
  per goal (find mail, write mail, file mail, people, calendar, reminders, notes, files, messages, health...) naming the tool
  for each step. It is built from the tools actually registered, so `TOOLS=essential`, a read-only server or an area that is
  off never points an agent at a tool it does not have. Tests check that every tool is in the map and that the instructions
  name only real tools. Three routing hints the map now covers were shortened in the rules.

## 0.12.0

- **Breaking: tool names.** Every tool is now `<area>_<verb>_<noun>`. The 36 names that had a verb alone are renamed below.
  `TOOLS` still accepts the old names (with a warning). Clients see the new names after reconnecting; update any prompt,
  allow list or deny list that names a tool.

  | Old | New | Old | New |
  |---|---|---|---|
  | `mail_search` | `mail_search_messages` | `reminders_list` | `reminders_list_reminders` |
  | `mail_send` | `mail_send_message` | `reminders_create` | `reminders_create_reminder` |
  | `mail_reply` | `mail_reply_to_message` | `reminders_update` | `reminders_update_reminder` |
  | `mail_forward` | `mail_forward_message` | `reminders_complete` | `reminders_complete_reminder` |
  | `mail_mark` | `mail_mark_messages` | `reminders_move` | `reminders_move_reminder` |
  | `mail_move` | `mail_move_messages` | `reminders_delete` | `reminders_delete_reminder` |
  | `mail_delete` | `mail_delete_messages` | `notes_list` | `notes_list_notes` |
  | `mail_unsubscribe` | `mail_unsubscribe_from_list` | `notes_read` | `notes_read_note` |
  | `calendar_rsvp` | `calendar_respond_to_event` | `notes_create` | `notes_create_note` |
  | `contacts_search` | `contacts_search_contacts` | `notes_update` | `notes_update_note` |
  | `contacts_get` | `contacts_get_contact` | `notes_append` | `notes_append_to_note` |
  | `contacts_create` | `contacts_create_contact` | `notes_move` | `notes_move_note` |
  | `contacts_update` | `contacts_update_contact` | `notes_delete` | `notes_delete_note` |
  | `contacts_delete` | `contacts_delete_contact` | `drive_list` | `drive_list_folder` |
  | `shortcuts_list` | `shortcuts_list_shortcuts` | `drive_search` | `drive_search_files` |
  | `shortcuts_run` | `shortcuts_run_shortcut` | `drive_read` | `drive_read_file` |
  | `drive_move` | `drive_move_item` | `drive_write` | `drive_write_file` |
  | `drive_trash` | `drive_trash_item` | `health_refresh` | `health_refresh_data` |

  Mac helper operation names are unchanged.
- **Apple Health** (`ENABLE_HEALTH`, off by default; Mac helper 0.7.0): daily figures, one day in detail, and freshness from
  exports the owner's iPhone writes with a Shortcut, kept in a private store on the Mac, plus a one-off import of the Health
  app's full export. Overlapping exports never count twice; a day without data is reported as missing, not as zero.
- **ChatGPT can sign in by default:** `OAUTH_ALLOWED_REDIRECT_HOSTS` now also lists `chatgpt.com` and `chat.openai.com`, and
  their origins are accepted, next to Claude and local clients such as Codex. Every sign-in still needs the owner password;
  a deployment that sets the variable itself keeps its own list.
- **Hidden text in mail:** Outlook's styling no longer sets off the warning; it appears only when the hidden part reads like
  instructions to an assistant. `mail_get_message(show_hidden=true)` shows what was hidden, marked as untrusted.

## 0.11.0

- **Injection hardening** (#71): an invitation allowlist and attendee cap (`INVITE_ALLOWLIST`, `MAX_ATTENDEES`); text hidden
  in HTML mail removed with a warning; subjects, display names and listings screened, not only bodies; an optional
  classifier of your own (`SAFETY_SCREEN=command:<path>`); agent-added contact addresses journaled and marked
  (`CONTACTS_ALLOW_EMAIL_CHANGES`); `MAIL_MAX_AGE_DAYS`; the agent cannot rewrite its own notes file in iCloud Drive.
- **iCloud MCP Control**, a menu bar app for the Mac (`menubar/`): status, health, pause, restart and stop, owner passcode,
  iCloud app-specific password, and the connected apps (which ones, when each was last used, sign out one or all).
- Admin API for it, off unless `ADMIN_PORT` is set: loopback only, on its own port, token in `DATA_DIR/admin-token`.
- Pause: while `DATA_DIR/paused` exists every tool except the diagnostics answers that the server is paused.
- A passcode or app-specific password changed through the admin API is stored in `DATA_DIR/overrides.json` and takes
  precedence over the environment.
- The approval page has a "Discard all" button per queue. It clears only the messages shown on the page, so one queued later
  stays. An exact repeat of a waiting message is queued once, and a full queue tells the agent not to retry.
- Safety warnings on a stranger's text in more places: unsubscribe results, the sample in a bulk-action preview, and the
  subjects shown before deleting a mail folder.
- A calendar event with an unreadable date (a malformed invitation) is left out of listings instead of failing them. The booking
  extractor keeps the other events of an attachment when one is broken.
- Fuzz tests for the parsers that read other people's data: contact cards, invitations and repeat rules, booking data,
  List-Unsubscribe headers and the Messages decoder.

## 0.10.0

- Apple Maps (`ENABLE_MAPS`, Mac helper 0.6.0): `maps_get_travel_time` (walking, cycling, driving, public transport; for a
  departure or arrival time) and `maps_search_places`. With Maps on, calendar travel time uses a measured value first, else a
  labelled Apple Maps estimate.
- iMessage (`ENABLE_IMESSAGE`): `imessage_list_chats`, `imessage_read_chat`, `imessage_search_messages` over your own Messages
  history (the whole history unless `IMESSAGE_MAX_AGE_DAYS` limits it; `IMESSAGE_HIDDEN_CHATS` hides chats; service senders
  such as banks and one-time codes are hidden unless `IMESSAGE_HIDE_SHORT_CODES=false`; handles match however they are
  written), and a "Catch up on my messages" prompt.
- iMessage sending (`imessage_send_message`), off by default: owner approval on `/outbox` by default (independent of mail),
  an allowlist that starts empty, and a never-send list on the server and on the Mac itself. iMessage only; each send confirmed.

## 0.9.0

- Saved drafts: `mail_send_draft` sends a draft exactly as saved (same checks and approval as `mail_send`; the draft then goes to
  Trash), `mail_update_draft` changes one without losing it.
- Mail folders: `mail_update_folder` renames, `mail_delete_folder` deletes; a folder's mail always goes to Trash first, after a
  confirm step. The mailbox's own folders are refused.
- Calendars: `calendar_create_calendar`, `calendar_update_calendar` (rename), `calendar_delete_calendar` (never the default
  calendar; one with events only after a preview and its token).
- Contact groups, in the format the Contacts app uses: list, read, create, rename, add and remove members, delete (only the
  group, never its members). A contact shows the groups it is in. Fixed: a group card was listed as if it were a person.
- Reminders (Mac helper 0.5.0): repeating reminders, extra alerts, listing completed reminders with when they were done, and
  creating, renaming and deleting lists (deleting a list with reminders needs a preview and its token: Reminders has no trash).
- A server call that needs a newer Mac helper says so and asks for the update, instead of failing with "unknown operation".

## 0.8.0

- **Calendar reads cannot be stalled by a stranger's invitation:** a series that would repeat more than 48 times a day
  (every second or minute, or an hourly or daily rule multiplied up with BYMINUTE / BYSECOND lists) is no longer expanded.
  The calendar library expanded such rules before our guard saw them, so one invitation could hang a read until the tool
  timed out. Only the series' dated exceptions come through; the result counts the skipped series in `series_not_expanded`
  and never repeats their text. New and updated events refuse such rules too.
- **Stale message numbers are always caught on destructive mail actions:** `uidvalidity` is now required on `mail_delete`,
  `mail_move` and `mail_mark`. Breaking: a call without it is refused, and the agent retries with the value every search,
  thread and changes result carries.
- **Forwarded state is back:** mail results say `forwarded` again (lost in 0.6.0 when results became leaner).
- The Mac's hostname is no longer shown by `icloud_get_helper_status`.
- Mac helper 0.4.2: note backups older than 30 days move to the Trash once a day (never deleted outright).
- The sign-in and outbox pages follow the system light or dark mode.
- A failing integration test now fails the build; `CHANGELOG.md` and `CONTRIBUTING.md` added.

## 0.7.0

- Every tool name follows `area_verb_noun`; eleven tools renamed (`mail_changes` became `mail_list_changes`, `icloud_now`
  became `icloud_get_time`, and so on). `TOOLS` still accepts the old names.
- `mail_send` and `mail_reply` explain attachments; the instructions say which areas need the Mac helper.
- Mac helper 0.4.1.

## 0.6.0

- Calendar about four times faster on real iCloud (warm connections, all calendars read at once); mail reads fetch text
  only; sign-in at start (`WARMUP_ON_START`).
- Instructions built from the enabled tools; your own rules with `AGENT_NOTES_FILE`; `icloud_get_time` (then `icloud_now`),
  replies owed, clash and duplicate checks, invitations still to answer.
- One safe retry on a dropped connection, never after a write; timeouts name the slow step. Mac helper 0.4.0.

## 0.5.0

- Security hardening from a full audit (read-only mode, IMAP search text, invitations on recurring events, no duplicate
  events on retry, contact card fields, scrubbed errors). `reminders_move`.

## 0.4.2

- Privacy release.

## 0.4.1

- `calendar_move_event`; a privacy check on every pull request.

## 0.4.0

- Reused mail connections, what-changed tokens, newsletter radar, safe bulk clean-up with undo, safe unsubscribe, exact
  bookings, editable notes, search inside Drive files, birthdays, Shortcuts.

## 0.3.0

- One-click Claude Desktop bundle, free time, RSVP, single dates of a series, invitation delivery reports, all-folder
  search, the health check.

## 0.2.0

- Local mode for Claude Desktop and Claude Code, postal addresses, reading many messages at once, PyPI.
