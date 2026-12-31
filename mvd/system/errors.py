"""The problems the system domain reports, each with a code the interface translates.

Every code has a text in the NL and EN catalogues under ``system.error.<code>``; the English
text here is for logs and for callers that only read the message.
"""

from __future__ import annotations

MESSAGES = {
    # Input
    "host_invalid": "Use a valid host name, without port, path, wildcard or IP address.",
    "path_invalid": "Use whole path segments such as / or /app, without a trailing slash.",
    "port_invalid": "A port is a whole number from 1 to 65535.",
    "transport_invalid": "The connection to the service is http or https.",
    "access_invalid": "Choose one of the access types.",
    "route_id_invalid": "The route id is not valid.",
    "route_unknown": "This route does not exist.",
    "edge_port_not_allowed": "Only a private tailnet or public funnel route has a Tailscale port.",
    "edge_port_invalid": "The Tailscale port is out of range.",
    "funnel_port_invalid": "A funnel route uses port 8443 or 10000; 443 stays untouched.",
    "public_name_needed": "A direct public route needs a public DNS name of your own.",
    "route_duplicate": "A route with this access, host and path exists already.",
    "too_many_routes": "There is a limit to the number of routes; remove one first.",
    "edge_port_taken": "This Tailscale port is assigned to another route.",
    "tls_conflict": "Use different host names for internal HTTPS and public certificates.",
    "port_reserved": "The service port clashes with a port the managed Caddy listens on.",
    "admin_port": "Routes to the admin ports of Caddy or Docker are not allowed.",
    "ports_clash": "Two listening ports of the managed Caddy are the same.",
    "domain_mode_invalid": "The domain option is existing or new.",
    "domain_unknown": "This domain is not in the list.",
    "domain_in_use": "A route still uses this domain.",
    # State of the system
    "settings_invalid": "A system setting is not valid (a port, or a path to a program).",
    "not_configured": "No Caddy runtime is configured: the stored routes can only be read.",
    "runtime_down": "The managed Caddy does not answer.",
    "frozen": "A change could not be confirmed. Changes are paused until the state is checked.",
    "stale": "The routes changed meanwhile. Reload and try again.",
    "plan_changed": "The reviewed change is out of date. Review the change again.",
    "nothing_changed": "Nothing changes.",
    "no_previous": "There is no earlier version to go back to.",
    "acknowledge_public": "Confirm first that this changes what the public can reach.",
    "acknowledge_handwritten": (
        "The machine's Caddyfile has a block of its own for this name. Remove that block"
        " without reloading, then confirm."
    ),
    "acknowledge_wildcard": (
        "A wildcard site of the machine answers for this name until now. Confirm that this"
        " route takes the name over."
    ),
    "busy": "Another change is being applied. Try again in a moment.",
    "caddy_rejected": "Caddy rejects this configuration. Nothing was applied.",
    "public_not_enabled": "Direct public HTTPS is not enabled for this installation.",
    "tailscale_off": "Publishing through Tailscale is switched off for this installation.",
    "tailscale_failed": "Tailscale did not confirm the change. Check sign-in and permissions.",
    "tailscale_not_running": "Tailscale is not running or not signed in.",
    "tailscale_name": "Serve and Funnel use the own .ts.net name of this machine.",
    "tailscale_unknown_state": "The Tailscale status has an unknown shape.",
    "tailscale_drift": "A Tailscale entry was changed outside MVD. Nothing is overwritten.",
    "tailscale_port_used": "Tailscale already uses the chosen port. It is not taken over.",
    "tailscale_unconfirmed": "The Tailscale entry could not be confirmed.",
    "edge_conflict": "A Tailscale entry on a port of MVD is not MVD's own. Nothing is touched.",
    "apply_failed": "The change was not applied; the previous configuration was restored.",
    "unfinished_change": "An earlier change was not finished and not undone. Changes are paused.",
    "reconcile_required": "An unfinished change was abandoned. Changes are paused until a recheck.",
    "intent_not_pending": "This unfinished change does not exist or is no longer pending.",
    "acknowledge_abandon": "Confirm first that you take over what the change left behind.",
    "restore_failed": "The previous configuration could not be confirmed. Changes are paused.",
    # Machines and their agents
    "machine_name_invalid": "A machine name is lowercase letters, digits and dashes, up to 31.",
    "machine_exists": "A machine with this name exists already.",
    "machine_unknown": "This machine does not exist.",
    "enrol_code_invalid": "The enrolment code is not valid, used or expired. Ask for a new one.",
    "not_a_machine": "This token does not belong to a machine agent.",
    "report_invalid": "The report of the agent has an unknown shape or is too large.",
    "machine_paused": "Changes to this machine are paused after a failed apply. Resume first.",
    "access_machine": (
        "On a machine a route is local, on your private network through its Caddy, or public."
    ),
    "access_runtime": (
        "Routes on your private network through Caddy belong to a machine,"
        " not to the built-in runtime."
    ),
    "applied_invalid": "The agent reported an unknown revision or result.",
    # Orders for machines (ADR 0016)
    "order_role_only": "Only a role with this right on this machine by name can give an order.",
    "order_not_allowed_there": "The machine itself does not allow this role to do this.",
    "order_action_unknown": "This machine has no action with this name.",
    "order_parameters_invalid": "Give exactly the parameters this action asks for.",
    "order_queue_full": "Too many orders wait for this machine. Try again later.",
    "order_hidden_parameter": (
        "A person cannot approve this order: the approval would hide one of its values or show"
        " a secret."
    ),
    "machine_session_unknown": "This session does not exist, or it is not yours.",
    "machine_session_ended": "This session is over. Open a new one.",
    "machine_session_busy": "Another session is root on this machine now. Try again later.",
    "machine_session_too_long": "This machine allows shorter sessions only.",
    "machine_command_invalid": "Give a command of at most 16 KB and a time limit up to an hour.",
    "stop_by_person": "Only a person, or a role with this right by name, stops everything.",
    "order_unknown": "This order does not exist, or it is not yours.",
    "order_result_invalid": "The agent reported a result for an unknown order.",
    "order_key_unusable": "The key that signs orders is not a private file of the server.",
    "machine_no_runner": "This machine takes no orders: no runner is installed on it.",
    "machines_stopped": "All orders for machines are stopped. A person has to start them again.",
    # DNS (ADR 0006 decision 6)
    "dns_unavailable": "The DNS provider could not be read. Try again later.",
    "dns_settings_invalid": "The DNS provider settings are not valid (account name or key).",
    "dns_invalid_record": "This DNS record is not valid (name, type, content or TTL).",
    "dns_unknown_zone": "This zone is not one of the zones MVD reads.",
    "dns_not_managed": "MVD does not manage this record, so it leaves it alone.",
    "dns_record_gone": "This record is no longer at the provider. Read DNS again.",
    "dns_record_exists": "MVD already manages this record.",
    "dns_unmanaged_conflict": (
        "A record MVD does not manage has this name. Leave it or remove it at the provider."
    ),
    "dns_revision_changed": "The managed records changed in the meantime. Read DNS again.",
    "dns_plan_changed": "The zone changed since the preview. Preview again.",
    "dns_apply_incomplete": (
        "The change did not fully reach the provider. What did happen is recorded."
    ),
    "dns_outcome_unknown": (
        "The change could not be confirmed, so it may or may not be made. Read DNS again."
    ),
    "dns_lock_unusable": (
        "The lock file for DNS changes is not a private file of the server. Nothing was changed."
    ),
    "dns_not_configured": "No DNS provider is set up.",
}


class SystemProblem(Exception):
    """A problem with a code. Subclasses say what kind; the code says which."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in MESSAGES:
            raise ValueError(f"unknown problem code {code!r}")
        super().__init__(MESSAGES[code])
        self.code = code
        self.detail = detail


class RouteError(SystemProblem, ValueError):
    """A route, a path or a domain the user entered is not acceptable."""


class StateError(SystemProblem):
    """The system is not in a state to do this (not configured, stale, paused, busy)."""


class RuntimeFailure(SystemProblem):
    """The managed Caddy or Tailscale refused or did not answer."""
