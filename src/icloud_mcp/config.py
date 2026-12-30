"""Environment-driven configuration."""
from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


# Where OAuth may send a signed-in client back to: Claude (claude.ai, claude.com), ChatGPT (chatgpt.com, chat.openai.com)
# and local clients such as Codex CLI (127.0.0.1, localhost). Every sign-in still needs the owner password.
DEFAULT_REDIRECT_HOSTS = "claude.ai,claude.com,chatgpt.com,chat.openai.com,localhost,127.0.0.1"

# Network timeouts in seconds, shared by IMAP, SMTP, CalDAV and CardDAV. The read timeout bounds each read (inactivity), not a
# whole request, so a large REPORT or mailbox fetch is not cut short. A read retried after a dead pooled connection (callctx) costs
# at most READ + CONNECT + READ, which has to stay under the default TOOL_TIMEOUT_SECONDS (tests/test_imap_pool.py checks it).
CONNECT_TIMEOUT = 8.0            # TCP connect and TLS handshake (for IMAP and SMTP also the greeting)
READ_TIMEOUT = 25.0
PROBE_TIMEOUT = 3.0              # a NOOP on a pooled IMAP or SMTP connection: one round trip, or the path is dead
DAV_PING_TIMEOUT = (3.0, 5.0)    # (connect, read) of the CalDAV keep-alive PROPFIND
LOGOUT_TIMEOUT = 2.0             # the courtesy LOGOUT of a healthy IMAP session being closed


SETTINGS_FILE = "settings.json"        # in DATA_DIR: settings the owner changed on the dashboard (DASHBOARD_EDITABLE only)
# What the dashboard may change. Everything about where and how the server listens, signs apps in and reaches its services stays
# in the environment: a browser session must never be able to open a new OAuth redirect, a port or a bridge.
DASHBOARD_EDITABLE = frozenset("""
ICLOUD_EMAIL_ADDRESS ICLOUD_DISPLAY_NAME EMAIL_SIGNATURE
ENABLE_MAIL ENABLE_CALENDAR ENABLE_CONTACTS TOOLS
ALLOW_SEND SEND_REQUIRES_APPROVAL SEND_ALLOWLIST MAX_RECIPIENTS SAVE_SENT_COPY ALLOW_PERMANENT_DELETE MAIL_MAX_AGE_DAYS
MAX_BODY_CHARS MAX_ATTACHMENT_BYTES OUTBOX_TTL_SECONDS OUTBOX_MAX
DEFAULT_TIMEZONE DEFAULT_CALENDAR ALLOW_CALENDAR_INVITES INVITE_ALLOWLIST MAX_ATTENDEES OWNER_ADDRESSES
CONTACTS_ALLOW_EMAIL_CHANGES
ENABLE_REMINDERS ENABLE_NOTES ENABLE_DRIVE ENABLE_MAPS ENABLE_PHOTOS ENABLE_PHOTOS_WRITE ENABLE_IMESSAGE ENABLE_HEALTH IMESSAGE_HIDDEN_CHATS IMESSAGE_VISIBLE_CHATS
IMESSAGE_MAX_AGE_DAYS IMESSAGE_HIDE_SHORT_CODES IMESSAGE_NEVER_SEND IMESSAGE_ALLOW_SEND IMESSAGE_SEND_REQUIRES_APPROVAL
IMESSAGE_SEND_ALLOWLIST SHORTCUTS_ALLOW BRIDGE_JOB_TIMEOUT_SECONDS
READ_ONLY
OWNER_PASSWORD_LOGIN DASHBOARD_SESSION_MINUTES AUDIT_LOG AUDIT_KEEP_DAYS
NOTICE_HOSTS NOTICE_PRIVATE_HOSTS
""".split())
_dashboard_values: dict[str, str] = {}   # the dashboard's values while Settings.from_env runs; they win over the environment


def _plugin_keys() -> frozenset[str]:
    from .plugins import env_keys, settings_keys
    return settings_keys() | env_keys()


def _plugin_secret_keys() -> frozenset[str]:
    from .plugins import secret_keys
    return secret_keys()


def editable_keys() -> frozenset[str]:
    """DASHBOARD_EDITABLE and what the service plugins let the owner change (their settings_keys)."""
    from .plugins import settings_keys
    return DASHBOARD_EDITABLE | settings_keys()


def read_dashboard_settings(data_dir: str) -> dict[str, str]:
    """DATA_DIR/settings.json, limited to DASHBOARD_EDITABLE. Unreadable or DASHBOARD_SETTINGS=off = none."""
    import json
    if os.environ.get("DASHBOARD_SETTINGS", "edit").strip().lower() == "off":
        return {}
    try:
        with open(os.path.join(data_dir, SETTINGS_FILE)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in editable_keys() and isinstance(v, str)} if isinstance(data, dict) else {}


# Settings written by the /setup page (DATA_DIR/accounts.json, see accounts.py), as environment names. While from_env runs
# they take the place of the environment, so a person's own accounts win over whatever the deployment set.
_OVERLAY: dict[str, str] = {}


def _env(name: str) -> str | None:
    """The dashboard's settings first, then the accounts from /setup, then the environment."""
    if name in _dashboard_values:
        return _dashboard_values[name]
    return _OVERLAY[name] if name in _OVERLAY else os.environ.get(name)


def _str(name: str, default: str = "") -> str:
    v = _env(name)
    return default if v is None or v.strip() == "" else v.strip()


def _bool(name: str, default: bool) -> bool:
    v = _env(name)
    if v is None or v.strip() == "":
        return default
    value = v.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    # Never guess: read as "off", a slip in SEND_REQUIRES_APPROVAL would let mail out without the owner.
    raise SystemExit(f"{name}={v.strip()!r} is neither true nor false. Nothing was started; correct the setting.")


OVERRIDES_FILE = "overrides.json"      # in DATA_DIR: credentials changed from the admin API (the menu bar app)
OVERRIDABLE = {"icloud_app_password": "ICLOUD_APP_PASSWORD", "owner_password": "MCP_OWNER_PASSWORD",
               # set together on the /setup page, so a person can connect their own Apple Account without handing it to anyone
               "icloud_username": "ICLOUD_USERNAME", "icloud_email_address": "ICLOUD_EMAIL_ADDRESS",
               "icloud_display_name": "ICLOUD_DISPLAY_NAME"}


def read_overrides(data_dir: str) -> dict[str, str]:
    """Credentials the owner changed through the admin API. They take precedence over the environment, so a changed passcode
    or app-specific password works the same whether the server runs under launchd, Docker or uvx. Unreadable = none."""
    import json
    try:
        with open(os.path.join(data_dir, OVERRIDES_FILE)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v.strip() for k, v in data.items() if k in OVERRIDABLE and isinstance(v, str) and v.strip()} if isinstance(data, dict) else {}


def owner_password_problem(value: str, bridge_token: str = "") -> str | None:
    """Why a passcode cannot be used, or None. The same rules for the environment and the admin API."""
    if len(value) < 12:
        return "The owner passcode must be at least 12 characters long."
    if "change-me" in value.lower():
        return "The owner passcode still has the placeholder value."
    if bridge_token and value == bridge_token:
        return "The owner passcode must differ from BRIDGE_TOKEN."
    return None


def _norm_handle(value: str) -> str:
    """A Messages handle in the form chat.db uses: emails lower-case, phone numbers as +digits (spaces, dashes, dots and brackets
    dropped); anything else (a group chat id) as given."""
    v = value.strip()
    if "@" in v:
        return v.lower()
    digits = re.sub(r"[\s().-]", "", v)
    return digits if re.fullmatch(r"\+?\d{5,}", digits) else v


def _int(name: str, default: int) -> int:
    v = _env(name)
    return default if v is None or v.strip() == "" else int(v)


def keychain_password(account: str, service: str = "icloud-mcp") -> str:
    """The app-specific password stored in the macOS login Keychain (see `icloud-mcp --store-password`), or ''.
    Only consulted when ICLOUD_APP_PASSWORD is not set, so the password never has to sit in a file or a client config."""
    import subprocess
    import sys

    if sys.platform != "darwin" or not account or not _bool("ICLOUD_KEYCHAIN", True):
        return ""
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _list(name: str, default: str = "") -> list[str]:
    return [p.strip() for p in _str(name, default).split(",") if p.strip()]


# The lists an approved request may add an entry to while the server runs (package 10, gate.allow): key -> (field, how an entry
# is stored). Every other setting still applies after a restart.
_LIVE_LISTS = {
    "SEND_ALLOWLIST": ("send_allowlist", lambda x: x.lower()),
    "INVITE_ALLOWLIST": ("invite_allowlist", lambda x: x.lower()),
    "IMESSAGE_SEND_ALLOWLIST": ("imessage_send_allowlist", lambda x: _norm_handle(x)),
}

_EMPTY_MEANS_ANYONE = frozenset({"SEND_ALLOWLIST", "INVITE_ALLOWLIST"})


def _plugin_list_spec(key: str) -> Any:
    """A plugin's list setting an approved request may add to (a `requestable` Spec of its settings group), or None."""
    from .plugins import load_plugins
    for p in load_plugins():
        if key in p.settings_keys and p.settings_group is not None:
            sp = next((x for x in p.settings_group().specs if x.key == key), None)
            if sp is not None and getattr(sp, "requestable", False) and sp.kind == "list":
                return sp
    return None


def _entries(value: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in value.split(",") if x.strip())


def add_live(s: "Settings", key: str, entry: str) -> None:
    """Add one entry to a list of this running server, as the owner approved it. The entry is written to the dashboard's settings
    as well, so the next start reads it from there. Only adds: a list never gets narrower here, and only the lists above or a
    plugin's requestable list (in its plugin values, docs/SENDGATE.md package 7, D7-5)."""
    if key not in _LIVE_LISTS:
        sp = _plugin_list_spec(key)
        if sp is None:
            raise KeyError(key)
        have = _entries(s.plugin_value(key, ""))
        if not have and getattr(sp, "empty_means_anyone", False):
            return
        value = entry.strip()
        if value and value not in have:
            values = dict(s.plugin_values)
            values[key] = ",".join((*have, value))
            object.__setattr__(s, "plugin_values", tuple(sorted(values.items())))   # the same single way in as for the core's lists
        return
    field, norm = _LIVE_LISTS[key]
    have = tuple(getattr(s, field))
    if not have and key in _EMPTY_MEANS_ANYONE:     # this server lets anyone through; one entry would shut out everyone else
        return
    value = norm(entry)
    if value and value not in have:
        object.__setattr__(s, field, have + (value,))      # Settings is frozen for everything else; this is the one way in


def live_matches(s: "Settings", key: str, value: str) -> bool:
    """Whether this running server already holds exactly `value` for one of the lists above (an entry approved meanwhile)."""
    if key not in _LIVE_LISTS:
        if _plugin_list_spec(key) is None:
            return False
        return set(_entries(value)) == set(_entries(s.plugin_value(key, "")))
    field, norm = _LIVE_LISTS[key]
    return {norm(x) for x in value.split(",") if x.strip()} == set(getattr(s, field))


@dataclass(frozen=True)
class Settings:
    # --- iCloud credentials -------------------------------------------------
    username: str                 # Apple ID used to log in
    app_password: str             # app-specific password (xxxx-xxxx-xxxx-xxxx)
    email_address: str            # From address (defaults to username)
    display_name: str
    signature: str                # plain-text signature appended to outgoing mail
    # --- mail transport -------------------------------------------------------
    imap_host: str
    imap_port: int
    imap_security: str            # ssl | starttls | none
    imap_username: str
    smtp_host: str
    smtp_port: int
    smtp_security: str            # starttls | ssl | none
    smtp_username: str
    save_sent_copy: bool
    allow_permanent_delete: bool
    max_recipients: int
    send_allowlist: tuple[str, ...]
    max_body_chars: int
    max_attachment_bytes: int
    # --- calendar -------------------------------------------------------------
    caldav_url: str
    caldav_username: str
    caldav_require_tls: bool
    default_timezone: str
    default_calendar: str         # calendar new events go to when none is named ('' = auto)
    # --- feature switches -----------------------------------------------------
    enable_mail: bool
    enable_calendar: bool
    enable_contacts: bool
    enable_reminders: bool        # Reminders via the Mac helper (opt-in; needs BRIDGE_TOKEN)
    enable_notes: bool            # Notes via the Mac helper (opt-in; needs BRIDGE_TOKEN)
    enable_drive: bool            # iCloud Drive via the Mac helper (opt-in; needs BRIDGE_TOKEN)
    bridge_token: str             # shared secret of the Mac helper
    bridge_port: int              # private HTTPS port the Mac helper polls (never served on the public port)
    bridge_tls_names: tuple[str, ...]
    bridge_job_timeout: int       # seconds to wait for the Mac before a tool call fails
    carddav_url: str
    carddav_username: str
    read_only: bool
    allow_send: bool
    require_approval: bool        # outgoing mail is queued until the owner approves it (Settings.approvals_url)
    outbox_ttl: int               # seconds a queued message stays approvable
    outbox_max: int               # max messages waiting for approval
    allow_calendar_invites: bool  # calendar writes that make iCloud email other people (attendees); also true for 'approve'
    # --- MCP server / OAuth ---------------------------------------------------
    public_url: str
    owner_password: str
    data_dir: str
    host: str
    port: int
    stateless_http: bool          # no server-side MCP sessions: a restart never invalidates a client's connection
    tool_timeout: int             # seconds before a tool call is abandoned with an error instead of hanging
    allowed_redirect_hosts: tuple[str, ...]
    access_token_ttl: int
    refresh_token_ttl: int
    refresh_grace_seconds: int = 60   # REFRESH_TOKEN_GRACE_SECONDS: a just-rotated refresh token still returns its replacement (0 = off)
    bridge_host: str = "127.0.0.1"  # address the bridge port binds to inside this process (0.0.0.0 only inside Docker, set by the image)
    local_mode: bool = False      # stdio for a desktop client on this computer: no OAuth, no public URL, no browser outbox
    tools: tuple[str, ...] = ()   # TOOLS: 'essential' and/or tool names to expose; empty = every tool of the enabled areas
    imap_pool_size: int = 3       # IMAP_POOL_SIZE: logged-in IMAP connections kept for reuse (0 = log in for every call)
    imap_idle_seconds: int = 600  # IMAP_IDLE_SECONDS: a pooled connection unused for longer is closed instead of reused
    caldav_pool_size: int = 4     # CALDAV_POOL_SIZE: CalDAV connections kept for reuse (calendars are read in parallel)
    caldav_keepalive_seconds: int = 600   # CALDAV_KEEPALIVE_SECONDS: keep pooled CalDAV connections warm this long after the last call (0 = off)
    caldav_auth: str = "auto"    # CALDAV_AUTH: 'basic' = Basic up front (https or loopback only); 'auto' = so for iCloud and loopback
    enable_maps: bool = False     # ENABLE_MAPS: Apple Maps travel times and place search via the Mac helper (needs BRIDGE_TOKEN)
    enable_photos: bool = False   # ENABLE_PHOTOS: read-only Photos search, albums, metadata and image data via the Mac helper (needs BRIDGE_TOKEN)
    enable_photos_write: bool = False   # ENABLE_PHOTOS_WRITE: Photos write tools (favorite, albums, trash) on top of ENABLE_PHOTOS; off unless asked for
    enable_imessage: bool = False  # ENABLE_IMESSAGE: read and search the owner's own iMessage history via the Mac helper
    enable_health: bool = False    # ENABLE_HEALTH: daily Apple Health figures from the owner's iPhone exports, via the Mac helper
    imessage_hidden_chats: tuple[str, ...] = ()    # IMESSAGE_HIDDEN_CHATS: chat ids (handles) never listed, read or searched
    imessage_visible_chats: tuple[str, ...] = ()   # IMESSAGE_VISIBLE_CHATS: when set, only these chats
    imessage_max_age_days: int = 0                 # IMESSAGE_MAX_AGE_DAYS: 0 = the whole history (default); e.g. 365 limits it
    imessage_hide_short_codes: bool = True         # IMESSAGE_HIDE_SHORT_CODES: hide service senders (banks, one-time codes): not email, not a full number
    imessage_never_send: tuple[str, ...] = ()      # IMESSAGE_NEVER_SEND: handles or chat ids nothing is ever sent to (e.g. an assistant's own Apple ID)
    imessage_allow_send: bool = False              # IMESSAGE_ALLOW_SEND: iMessage chats can be written to through messages_send_request at all
    imessage_send_requires_approval: bool = True   # IMESSAGE_SEND_REQUIRES_APPROVAL: every iMessage waits for the owner (independent of mail)
    imessage_send_allowlist: tuple[str, ...] = ()  # IMESSAGE_SEND_ALLOWLIST: who may receive; empty = nobody, "*" = anyone
    # the settings a service plugin declares (its settings_keys), as set on the dashboard or in the environment: plugin_value(key)
    plugin_values: tuple[tuple[str, str], ...] = ()

    # a plugin's secret environment names (its secret_keys), apart from plugin_values: never shown, never editable
    plugin_secrets: tuple[tuple[str, str], ...] = dataclasses.field(default=(), repr=False, compare=False)

    def plugin_value(self, key: str, default: str = "") -> str:
        """A service plugin's own setting: the dashboard's value, else the environment's, else `default`."""
        return next((v for k, v in self.plugin_values if k == key), default)

    def plugin_secret(self, key: str) -> str:
        """A service plugin's secret from the environment, '' when unset. Plugins read it through PluginContext.secret."""
        return next((v for k, v in self.plugin_secrets if k == key), "")
    warmup_on_start: bool = True  # WARMUP_ON_START: log in to mail, calendar and contacts in the background right after start
    tool_workers: int = 8         # TOOL_WORKERS: threads that run tool calls, so parallel calls do not queue behind each other
                                  # (Mac helper tools use a pool of their own, min(TOOL_WORKERS, 6), so they never hold these)
    agent_notes_file: str = ""    # AGENT_NOTES_FILE: the owner's own rules for agents, appended to the instructions (never shipped)
    invite_allowlist: tuple[str, ...] = ()   # INVITE_ALLOWLIST: addresses/domains that may be invited when invites are on (empty = anyone)
    max_attendees: int = 10                 # MAX_ATTENDEES: most guests one event may carry through the connector
    contacts_allow_email_changes: bool = True  # CONTACTS_ALLOW_EMAIL_CHANGES: false = agents cannot add or replace emails/phones on cards
    mail_max_age_days: int = 0              # MAIL_MAX_AGE_DAYS: 0 = whole mailbox; N = searches never reach further back than N days
    safety_screen: str = ""                 # SAFETY_SCREEN: "" (built-in patterns) or "command:<path>" (the owner's own classifier)
    approval_locked: bool = False           # APPROVAL_LOCKED: refuse to start unless mail approval is on and the dashboard cannot turn it off
    owner_addresses: tuple[str, ...] = ()   # OWNER_ADDRESSES: more addresses that are the owner's (aliases), e.g. on invitations
    shortcuts_allow: tuple[str, ...] = ()   # SHORTCUTS_ALLOW: exact Shortcut names the assistant may run (the Mac keeps its own list too)
    client_ip_header: str = "auto"  # CLIENT_IP_HEADER: which header names the caller for the sign-in lockout (see auth.client_source)
    admin_port: int = 0           # ADMIN_PORT: loopback-only admin API for the menu bar app (0 = off); never the tunnelled port
    owner_access_team: str = ""   # OWNER_ACCESS_TEAM_DOMAIN: Cloudflare Access team domain (e.g. myteam.cloudflareaccess.com)
    owner_access_aud: str = ""    # OWNER_ACCESS_AUD: AUD tag of the Access application in front of /outbox
    owner_access_emails: tuple[str, ...] = ()  # OWNER_ACCESS_EMAILS: Access identities that count as the owner (all three set = on)
    owner_access_certs_file: str = ""  # OWNER_ACCESS_CERTS_FILE: read the team keys from this JSON file instead of fetching them (egress-locked hosts)
    owner_tailscale_logins: tuple[str, ...] = ()  # OWNER_TAILSCALE_LOGINS: Tailscale logins that count as the owner (with TRUSTED_PROXY_IPS)
    trusted_proxy_ips: tuple[str, ...] = ()  # TRUSTED_PROXY_IPS: addresses or CIDR ranges of the proxy whose Tailscale-User-Login header is believed
    file_token_prefix: str = ""   # FILE_TOKEN_PREFIX: starts every upload token (/files/<prefix>.<token>), so a proxy in front of
                                  # several servers on one address can tell whose upload it is without reading the body
    overrides_active: tuple[str, ...] = ()  # which OVERRIDABLE settings come from DATA_DIR/overrides.json (names only)
    json_response: bool = True    # MCP_JSON_RESPONSE: answer each POST with one JSON body instead of an SSE stream
    structured_content: bool = False  # MCP_STRUCTURED_CONTENT: also send each result as structuredContent (for a client that needs it)
    dashboard: bool = True        # DASHBOARD: the owner's dashboard at /dashboard (hosted mode only)
    feedbackkit_url: str = ""     # FEEDBACKKIT_URL: a FeedbackKit gateway's origin; with FEEDBACKKIT_PROJECT Settings offers "Send feedback"
    feedbackkit_project: str = "" # FEEDBACKKIT_PROJECT: the project's public key (fk_pub_...); empty = off
    owner_password_login: bool = True   # OWNER_PASSWORD_LOGIN: false = the dashboard signs in with a passkey only (once one exists)
    dashboard_session_minutes: int = 30  # DASHBOARD_SESSION_MINUTES: a dashboard session ends after this long without use
    audit_log: bool = True        # AUDIT_LOG: record writes, approvals and sign-ins in DATA_DIR/audit.jsonl
    audit_keep_days: int = 90     # AUDIT_KEEP_DAYS: how long activity entries are kept
    notice_hosts: tuple[str, ...] = ()          # NOTICE_HOSTS: hosts a notice receiver's URL may use (empty = no notice leaves)
    notice_private_hosts: tuple[str, ...] = ()  # NOTICE_PRIVATE_HOSTS: of those, the ones that may resolve to a private address
    invites_require_approval: bool = False  # ALLOW_CALENDAR_INVITES=approve: such writes wait for the owner on the dashboard
    dashboard_settings: str = "edit"        # DASHBOARD_SETTINGS: edit | view (shown, not changeable) | off (settings.json ignored)
    settings_active: tuple[str, ...] = ()   # which settings come from DATA_DIR/settings.json (names only)
    mail_password: str = ""       # MAIL_PASSWORD: IMAP and SMTP password when mail is another account than the Apple ID ('' = app_password)
    caldav_password: str = ""     # CALDAV_PASSWORD: the same for the calendar account
    carddav_password: str = ""    # CARDDAV_PASSWORD: the same for the contacts account
    read_only_areas: tuple[str, ...] = ()     # READ_ONLY_AREAS: mail, calendar, contacts that are read-only on their own
    calendars_visible: tuple[str, ...] = ()   # CALENDARS_VISIBLE: calendar URLs the assistant may see (empty = all)
    accounts_file: bool = False   # the accounts come from DATA_DIR/accounts.json (the /setup page), not the environment

    @classmethod
    def from_env(cls, dashboard_values: dict[str, str] | None = None) -> "Settings":
        """The environment, with the accounts from /setup and the owner's dashboard settings on top (or `dashboard_values`
        instead of the stored ones, to test a change)."""
        from .accounts import env_overlay
        global _dashboard_values, _OVERLAY
        mode = os.environ.get("DASHBOARD_SETTINGS", "edit").strip().lower() or "edit"
        if mode not in ("edit", "view", "off"):              # a slip in "off" would let settings.json override the environment
            raise SystemExit(f"DASHBOARD_SETTINGS={mode!r} must be edit, view or off. Nothing was started; correct the setting.")
        data_dir = os.environ.get("DATA_DIR", "").strip() or "./data"
        values = read_dashboard_settings(data_dir) if dashboard_values is None else \
            {k: v for k, v in dashboard_values.items() if k in editable_keys()}
        overlay = env_overlay(data_dir)
        _dashboard_values, _OVERLAY = values, overlay
        try:
            return dataclasses.replace(cls._from_env(bool(overlay)), settings_active=tuple(sorted(values)),
                                       dashboard_settings=mode)
        finally:
            _dashboard_values, _OVERLAY = {}, {}

    @classmethod
    def _from_env(cls, accounts_file: bool = False) -> "Settings":
        overrides = read_overrides(_str("DATA_DIR", "./data"))
        if accounts_file:          # the account settings of the /setup page replace older single-account overrides
            overrides = {k: v for k, v in overrides.items() if k == "owner_password"}
        username = overrides.get("icloud_username") or _str("ICLOUD_USERNAME")
        read_only = _bool("READ_ONLY", False)
        return cls(
            username=username,
            app_password=(overrides.get("icloud_app_password") or _str("ICLOUD_APP_PASSWORD")
                          or keychain_password(username, _str("ICLOUD_KEYCHAIN_SERVICE", "icloud-mcp"))).replace(" ", ""),
            email_address=overrides.get("icloud_email_address") or _str("ICLOUD_EMAIL_ADDRESS", username),
            display_name=overrides.get("icloud_display_name") or _str("ICLOUD_DISPLAY_NAME"),
            signature=_str("EMAIL_SIGNATURE").replace("\\n", "\n"),
            imap_host=_str("IMAP_HOST", "imap.mail.me.com"),
            imap_port=_int("IMAP_PORT", 993),
            imap_security=_str("IMAP_SECURITY", "ssl").lower(),
            imap_username=_str("IMAP_USERNAME", username),
            smtp_host=_str("SMTP_HOST", "smtp.mail.me.com"),
            smtp_port=_int("SMTP_PORT", 587),
            smtp_security=_str("SMTP_SECURITY", "starttls").lower(),
            smtp_username=_str("SMTP_USERNAME", username),
            save_sent_copy=_bool("SAVE_SENT_COPY", True),
            allow_permanent_delete=_bool("ALLOW_PERMANENT_DELETE", False),
            max_recipients=_int("MAX_RECIPIENTS", 25),
            send_allowlist=tuple(x.lower() for x in _list("SEND_ALLOWLIST")),
            max_body_chars=_int("MAX_BODY_CHARS", 30000),
            max_attachment_bytes=_int("MAX_ATTACHMENT_BYTES", 5 * 1024 * 1024),
            caldav_url=_str("CALDAV_URL", "https://caldav.icloud.com"),
            caldav_username=_str("CALDAV_USERNAME", username),
            caldav_require_tls=_bool("CALDAV_REQUIRE_TLS", True),
            default_timezone=_str("DEFAULT_TIMEZONE", "UTC"),
            default_calendar=_str("DEFAULT_CALENDAR"),
            enable_mail=_bool("ENABLE_MAIL", True),
            enable_calendar=_bool("ENABLE_CALENDAR", True),
            enable_contacts=_bool("ENABLE_CONTACTS", True),
            enable_reminders=_bool("ENABLE_REMINDERS", False),
            enable_notes=_bool("ENABLE_NOTES", False),
            enable_drive=_bool("ENABLE_DRIVE", False),
            bridge_token=_str("BRIDGE_TOKEN"),
            bridge_port=_int("BRIDGE_PORT", 8001),
            bridge_tls_names=tuple(_list("BRIDGE_TLS_NAMES")),
            bridge_job_timeout=_int("BRIDGE_JOB_TIMEOUT_SECONDS", 60),
            carddav_url=_str("CARDDAV_URL", "https://contacts.icloud.com"),
            carddav_username=_str("CARDDAV_USERNAME", username),
            read_only=read_only,
            allow_send=_bool("ALLOW_SEND", True) and not read_only,   # READ_ONLY means no sending and no drafts either
            require_approval=_bool("SEND_REQUIRES_APPROVAL", True),
            outbox_ttl=_int("OUTBOX_TTL_SECONDS", 24 * 3600),
            outbox_max=_int("OUTBOX_MAX", 50),
            allow_calendar_invites=_str("ALLOW_CALENDAR_INVITES").lower() == "approve" or _bool("ALLOW_CALENDAR_INVITES", False),
            public_url=_str("MCP_PUBLIC_URL").rstrip("/"),
            owner_password=overrides.get("owner_password") or _str("MCP_OWNER_PASSWORD"),
            data_dir=_str("DATA_DIR", "./data"),
            host=_str("MCP_HOST", "127.0.0.1"),
            port=_int("MCP_PORT", 8000),
            stateless_http=_bool("MCP_STATELESS", True),
            tool_timeout=_int("TOOL_TIMEOUT_SECONDS", 60),
            allowed_redirect_hosts=tuple(
                h.lower() for h in _list("OAUTH_ALLOWED_REDIRECT_HOSTS", DEFAULT_REDIRECT_HOSTS)
            ),
            access_token_ttl=_int("ACCESS_TOKEN_TTL", 3600),
            refresh_token_ttl=_int("REFRESH_TOKEN_TTL", 60 * 60 * 24 * 30),
            refresh_grace_seconds=max(0, min(_int("REFRESH_TOKEN_GRACE_SECONDS", 60), 300)),
            bridge_host=_str("BRIDGE_HOST", "127.0.0.1"),
            tools=tuple(_list("TOOLS")),
            imap_pool_size=max(0, min(_int("IMAP_POOL_SIZE", 3), 8)),
            imap_idle_seconds=max(30, _int("IMAP_IDLE_SECONDS", 600)),
            caldav_pool_size=max(1, min(_int("CALDAV_POOL_SIZE", 4), 8)),
            caldav_keepalive_seconds=max(0, _int("CALDAV_KEEPALIVE_SECONDS", 600)),
            caldav_auth=_str("CALDAV_AUTH", "auto").lower(),
            enable_maps=_bool("ENABLE_MAPS", False),
            enable_photos=_bool("ENABLE_PHOTOS", False),
            enable_photos_write=_bool("ENABLE_PHOTOS_WRITE", False),
            enable_imessage=_bool("ENABLE_IMESSAGE", False),
            enable_health=_bool("ENABLE_HEALTH", False),
            imessage_hidden_chats=tuple(_norm_handle(x) for x in _list("IMESSAGE_HIDDEN_CHATS") if x.strip()),
            imessage_visible_chats=tuple(_norm_handle(x) for x in _list("IMESSAGE_VISIBLE_CHATS") if x.strip()),
            imessage_max_age_days=max(0, _int("IMESSAGE_MAX_AGE_DAYS", 0)),
            imessage_hide_short_codes=_bool("IMESSAGE_HIDE_SHORT_CODES", True),
            imessage_never_send=tuple(_norm_handle(x) for x in _list("IMESSAGE_NEVER_SEND") if x.strip()),
            imessage_allow_send=_bool("IMESSAGE_ALLOW_SEND", False),
            imessage_send_requires_approval=_bool("IMESSAGE_SEND_REQUIRES_APPROVAL", True),
            imessage_send_allowlist=tuple(x.strip() if x.strip() == "*" else _norm_handle(x) for x in _list("IMESSAGE_SEND_ALLOWLIST") if x.strip()),
            plugin_values=tuple((k, v) for k in sorted(_plugin_keys() - _plugin_secret_keys()) if (v := _env(k)) is not None),
            plugin_secrets=tuple((k, v.strip()) for k in sorted(_plugin_secret_keys()) if (v := _env(k)) is not None and v.strip()),
            warmup_on_start=_bool("WARMUP_ON_START", True),
            tool_workers=max(2, min(_int("TOOL_WORKERS", 8), 32)),
            agent_notes_file=_str("AGENT_NOTES_FILE"),
            invite_allowlist=tuple(x.lower() for x in _list("INVITE_ALLOWLIST")),
            max_attendees=max(1, _int("MAX_ATTENDEES", 10)),
            contacts_allow_email_changes=_bool("CONTACTS_ALLOW_EMAIL_CHANGES", True),
            mail_max_age_days=max(0, _int("MAIL_MAX_AGE_DAYS", 0)),
            owner_access_team=_str("OWNER_ACCESS_TEAM_DOMAIN").removeprefix("https://").rstrip("/").lower(),
            owner_access_aud=_str("OWNER_ACCESS_AUD"),
            owner_access_emails=tuple(x.strip().lower() for x in _list("OWNER_ACCESS_EMAILS") if x.strip()),
            owner_access_certs_file=_str("OWNER_ACCESS_CERTS_FILE"),
            owner_tailscale_logins=tuple(x.strip().lower() for x in _list("OWNER_TAILSCALE_LOGINS") if x.strip()),
            trusted_proxy_ips=tuple(x.strip() for x in _list("TRUSTED_PROXY_IPS") if x.strip()),
            safety_screen=_str("SAFETY_SCREEN"),
            approval_locked=_bool("APPROVAL_LOCKED", False),
            owner_addresses=tuple(a.strip().lower() for a in _list("OWNER_ADDRESSES") if a.strip()),
            shortcuts_allow=tuple(n.strip() for n in _str("SHORTCUTS_ALLOW").split(";" if ";" in _str("SHORTCUTS_ALLOW") else ",") if n.strip()),
            client_ip_header=_str("CLIENT_IP_HEADER", "auto").lower(),
            admin_port=max(0, _int("ADMIN_PORT", 0)),
            file_token_prefix=_str("FILE_TOKEN_PREFIX").lower(),
            overrides_active=tuple(OVERRIDABLE[k] for k in sorted(overrides)),
            json_response=_bool("MCP_JSON_RESPONSE", True),
            structured_content=_bool("MCP_STRUCTURED_CONTENT", False),
            dashboard=_bool("DASHBOARD", True),
            feedbackkit_url=_str("FEEDBACKKIT_URL"),
            feedbackkit_project=_str("FEEDBACKKIT_PROJECT"),
            owner_password_login=_bool("OWNER_PASSWORD_LOGIN", True),
            dashboard_session_minutes=max(5, min(_int("DASHBOARD_SESSION_MINUTES", 30), 720)),
            audit_log=_bool("AUDIT_LOG", True),
            audit_keep_days=max(1, min(_int("AUDIT_KEEP_DAYS", 90), 3650)),
            notice_hosts=tuple(h.strip().lower() for h in _list("NOTICE_HOSTS") if h.strip()),
            notice_private_hosts=tuple(h.strip().lower() for h in _list("NOTICE_PRIVATE_HOSTS") if h.strip()),
            invites_require_approval=_str("ALLOW_CALENDAR_INVITES").lower() == "approve",
            mail_password=_str("MAIL_PASSWORD"),
            caldav_password=_str("CALDAV_PASSWORD"),
            carddav_password=_str("CARDDAV_PASSWORD"),
            read_only_areas=tuple(a for a in _list("READ_ONLY_AREAS") if a in ("mail", "calendar", "contacts")),
            calendars_visible=tuple(u.rstrip("/") for u in _list("CALENDARS_VISIBLE")),
            accounts_file=accounts_file,
        )

    # ------------------------------------------------------------------
    @property
    def own_addresses(self) -> set[str]:
        """Every address that is the owner: the account address, the Apple ID, the mail logins and OWNER_ADDRESSES."""
        return {a.strip().lower() for a in (self.email_address, self.username, self.imap_username, self.smtp_username,
                                            *self.owner_addresses) if a and "@" in a}

    @property
    def effective_tool_timeout(self) -> int:
        """TOOL_TIMEOUT_SECONDS, but at most 90 s over HTTP with JSON responses: then no byte goes out until the tool finishes,
        and Cloudflare gives up on an origin that has sent nothing for 100 s (524)."""
        return min(self.tool_timeout, 90) if self.json_response and not self.local_mode else self.tool_timeout

    @property
    def mail_secret(self) -> str:
        return self.mail_password or self.app_password

    @property
    def caldav_secret(self) -> str:
        return self.caldav_password or self.app_password

    @property
    def carddav_secret(self) -> str:
        return self.carddav_password or self.app_password

    def writable(self, area: str) -> bool:
        """Whether tools that change things are offered for mail, calendar or contacts."""
        return not self.read_only and area not in self.read_only_areas

    @property
    def bridge_enabled(self) -> bool:
        return (self.enable_reminders or self.enable_notes or self.enable_drive or self.enable_maps or self.enable_photos or self.enable_imessage
                or self.enable_health or bool(self.shortcuts_allow))

    @property
    def approvals_url(self) -> str:
        """Where the owner approves what agents queued: the dashboard's Approvals page, or /outbox when the dashboard is off."""
        return f"{self.public_url}/dashboard" if self.dashboard else f"{self.public_url}/outbox"

    def approval_link(self, kind: str, item_id: str) -> str:
        """The page that opens one queued item, so the owner lands on it from a chat or a notification; /outbox shows all."""
        return f"{self.public_url}/dashboard#/item/{kind}:{item_id}" if self.dashboard else self.approvals_url

    @property
    def public_host(self) -> str:
        return urlparse(self.public_url).netloc

    def validate_for_mail_calendar(self) -> None:
        missing = [n for n, v in (("ICLOUD_USERNAME", self.username), ("ICLOUD_APP_PASSWORD", self.app_password)) if not v]
        if missing:
            raise SystemExit(f"Missing required environment variable(s): {', '.join(missing)}")
        for name, mode in (("IMAP_SECURITY", self.imap_security), ("SMTP_SECURITY", self.smtp_security)):
            if mode not in ("ssl", "starttls", "none"):      # anything else would sign in without encryption
                raise SystemExit(f"{name}={mode!r} must be ssl, starttls or none. Nothing was started; correct the setting.")
        if self.caldav_auth not in ("auto", "basic"):        # anything else was quietly read as auto
            raise SystemExit(f"CALDAV_AUTH={self.caldav_auth!r} must be auto or basic. Nothing was started; correct the setting.")
        if self.approval_locked and not self.require_approval:
            raise SystemExit("APPROVAL_LOCKED is on, but SEND_REQUIRES_APPROVAL is off (in the environment or in DATA_DIR/settings.json). "
                             "Turn approval on, or remove the lock.")
        if self.approval_locked and self.dashboard_settings == "edit":
            raise SystemExit("APPROVAL_LOCKED is on, but the dashboard could turn approval off. Set DASHBOARD_SETTINGS to view or off.")

    def _refuse_placeholders(self, checks: list[tuple[str, bool]]) -> None:
        stale = [name for name, is_placeholder in checks if is_placeholder]
        if stale:
            raise SystemExit(f"{', '.join(stale)} still has the placeholder value from .env.example. Set your own value.")

    def _validate_bridge_and_areas(self) -> None:
        if self.enable_photos_write and not self.enable_photos:
            raise SystemExit("ENABLE_PHOTOS_WRITE needs ENABLE_PHOTOS: the Photos write tools build on the Photos area.")
        if self.bridge_enabled:
            if len(self.bridge_token) < 32 or "change-me" in self.bridge_token.lower():
                raise SystemExit("ENABLE_REMINDERS / ENABLE_NOTES / ENABLE_DRIVE / ENABLE_MAPS / ENABLE_PHOTOS / ENABLE_IMESSAGE / ENABLE_HEALTH / SHORTCUTS_ALLOW need BRIDGE_TOKEN: a random secret of at least 32 characters "
                                 "(for example `python3 -c \"import secrets; print(secrets.token_urlsafe(32))\"`).")
            if self.owner_password and self.bridge_token == self.owner_password:
                raise SystemExit("BRIDGE_TOKEN must differ from MCP_OWNER_PASSWORD.")
        if not (self.enable_mail or self.enable_calendar or self.enable_contacts):
            raise SystemExit("ENABLE_MAIL, ENABLE_CALENDAR and ENABLE_CONTACTS are all false; nothing to serve.")
        if self.file_token_prefix and not re.fullmatch(r"[a-z0-9]{1,16}", self.file_token_prefix):
            raise SystemExit("FILE_TOKEN_PREFIX may only hold letters and digits (at most 16), for example 'a' or 'alice'.")

    def validate_for_local(self) -> None:
        """Local (stdio) mode: the desktop client on this computer starts the server itself, so there is no public URL or owner password."""
        self.validate_for_mail_calendar()
        self._refuse_placeholders([
            ("ICLOUD_APP_PASSWORD", "xxxx-xxxx" in self.app_password.lower()),
            ("ICLOUD_USERNAME", self.username.lower() == "you@icloud.com"),
        ])
        self._validate_bridge_and_areas()

    def validate_for_server(self) -> None:
        self.validate_for_mail_calendar()
        # Refuse to run with the untouched values from .env.example: a public mailbox server must not start with a guessable password.
        placeholders = [
            ("MCP_OWNER_PASSWORD", "change-me" in self.owner_password.lower()),
            ("ICLOUD_APP_PASSWORD", "xxxx-xxxx" in self.app_password.lower()),
            ("ICLOUD_USERNAME", self.username.lower() == "you@icloud.com"),
            ("MCP_PUBLIC_URL", (urlparse(self.public_url).hostname or "") == "icloud-mcp.example.com"),
        ]
        self._refuse_placeholders(placeholders)
        if not self.public_url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
            raise SystemExit("MCP_PUBLIC_URL must be the public https:// URL of this server (no trailing path).")
        if len(self.owner_password) < 12:
            raise SystemExit("MCP_OWNER_PASSWORD must be set and at least 12 characters long.")
        if not re.fullmatch(r"auto|cf-connecting-ip|x-forwarded-for(:[1-9])?|none", self.client_ip_header):
            raise SystemExit("CLIENT_IP_HEADER must be auto, cf-connecting-ip, x-forwarded-for, x-forwarded-for:2 (two proxies) or none.")
        if self.admin_port and self.admin_port in (self.port, self.bridge_port):
            raise SystemExit("ADMIN_PORT must differ from MCP_PORT and BRIDGE_PORT: the admin API is never served on another port.")
        self._validate_bridge_and_areas()
