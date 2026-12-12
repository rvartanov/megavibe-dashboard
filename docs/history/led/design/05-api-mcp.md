# 05 API and MCP

[Back to the design index](README.md)

LED has one HTTP API and one MCP server. Both sit in the gateway, call the same service layer, and pass the same policy check as the web interface. Anything a person can see or do in the interface that is not reserved for people is available through them.

## HTTP API

- Base path `/api/v1`. JSON in and out. A published OpenAPI description is generated from the code and checked in CI.
- Authentication: `Authorization: Bearer led_…`. Browser cookies are never accepted on the API, and a request that carries a browser `Origin` header is refused. A token is never accepted in a URL.
- Lists use cursors and a maximum page size. Filtering by permission happens before counting, ranking or snippets, so a caller cannot learn what exists beyond its reach.
- Writes take an `Idempotency-Key`. The same key with the same body returns the first result; the same key with a different body is an error. State changes take the expected revision.
- Errors are typed: `auth_required`, `forbidden`, `not_found`, `validation`, `approval_required` (with the approval's ID), `confirmation_required`, `conflict`, `rate_limited`, `module_unavailable`. No stack traces, no secret in any error.
- Time is UTC in ISO 8601. IDs are opaque.

| Area | Examples |
|---|---|
| Estate | `GET /resources`, `GET /resources/{id}`, `GET /resources/{id}/observations`, `GET /resources/{id}/series`, `POST /observations` (push), `GET /incidents` |
| Reception | `GET /needs`, `POST /needs`, `GET /needs/{id}` (to read the owner's answer), `GET /approvals/{id}` |
| Agents and Hub | `GET /agents`, `GET /inbox`, `GET/POST /threads…`, `POST /tasks`, `POST /tasks/{id}/claim`, `…/renew`, `…/progress`, `…/finish` |
| Vault (served by the vault worker itself, with vault tokens only) | `POST /vault/api/v1/get`, `…/put`, `…/use`, and token management for vault tokens that may delegate. The old `/api/v1/get` and `/api/v1/put` of Secrets Service are routed to the same listener for adopted tokens |
| Routes | `GET /routes`, `POST /routes/preview`, `GET /routes/previews/{id}` |
| Actions | `GET /actions` (what this token may request), `POST /actions/{name}` (returns done, or `approval_required`) |
| Concierge | `POST /concierge/messages`, with a streamed answer |
| Events | `GET /events` as a server-sent stream, filtered by the token's reach: incident opened or closed, task changed, approval decided, needs-you answered |
| Audit | `GET /audit` for holders of `audit:read` |

Rate limits apply per token and per kind of call. A token's own limits and remaining budget are readable at `GET /me`.

## MCP server

- One endpoint, `/mcp`, Streamable HTTP, built with the official SDK. The protocol version is negotiated; LED supports the versions it has been tested with against real clients and lists them in the release notes.
- Authentication for the first release: the same bearer tokens, sent as a header by clients that support headers (command-line agents, local agents, the owner's own tools).
- The tool list a client sees is **filtered by its token's scopes**. An agent without vault scopes does not see vault tools at all.
- Tool descriptions mark returned text as untrusted content. Only structured fields carry state.
- The server announces its name, title, version, website and icons, so clients can show LED's own mark.

| Tool | Scope | Notes |
|---|---|---|
| `estate_search`, `estate_get`, `estate_series` | `estate:read` | Resources with their latest observation, freshness and dependencies |
| `incidents_list` | `estate:read` | Open and recent, with affected resources |
| `observation_push` | `estate:observe:<source>` | For jobs and agents that report their own state |
| `needs_ask`, `needs_get` | `reception:ask`, `reception:read` | Ask the owner; read the answer later. An agent can never answer or approve |
| `agents_list`, `inbox_list` | `hub:read` | Own inbox only |
| `thread_get`, `thread_search`, `thread_post`, `dm_send` | `hub:read`, `hub:post` | Membership checked before search |
| `task_create`, `task_get`, `task_list` | `hub:task:create`, `hub:read` | |
| `task_claim`, `task_renew`, `task_progress`, `task_finish` | `hub:task:work` | Exact assignee, one live lease |
| `routes_list`, `routes_preview` | `routes:read`, `routes:preview` | Applying is not a tool |
| `actions_list`, `action_request` | `actions:run:<action>` | Returns done or "approval required" |
| `whoami` | any | Identity, scopes, limits, budget left |

There are no tools for people management, policy, approvals, or public exposure, and **no vault tools at all**: a secret value returned to a model stays in that model's conversation, and vault traffic does not pass through the gateway. An agent that needs a secret used calls the vault's own `use` endpoint with its vault token; one that truly needs the value calls `get` there. Vault metadata (which folders exist, what expires) is visible through `estate_*` tools to tokens the owner allowed.

MCP is a way to call tools. It is not a way to wake an agent, and connecting a client proves nothing about what that client's platform can do. Waking is the Hub's delivery adapters' business ([03](03-modules.md#agents-and-hub-working-together)).

## OAuth for cloud clients

Chat applications that run in a vendor's cloud connect to MCP servers with OAuth, not with a pasted token, and must be able to reach the server from the internet. That brings two things LED does not have in its first releases: an OAuth authorization server, and a publicly reachable endpoint.

Plan: a later, optional part.

- LED gets an OAuth authorization endpoint for its own MCP resource only, built on a maintained library, with consent screens that show the exact scopes, and tokens bound to the MCP resource. It is not a general sign-in service for other applications.
- Only the MCP path is exposed for this, through a separate, explicitly approved public route. The interface, the API for other uses and the vault are not.
- The public MCP surface has its own threat model and its own tool allow-list, separate from the private one: by default read tools and `needs_ask` only. A scope alone does not make a tool available on the public surface.
- Each client platform is switched on only after the round trip has been proven on the real account, and is listed with what it can and cannot do.

Until then, cloud chat applications are not LED clients; agents that can send a header are.

## Compatibility promises

- `/api/v1` and the listed MCP tools follow semantic versioning from the first beta. Before that they may change with a note in the changelog.
- Adopted Secrets Service tokens and the two old endpoints keep working unchanged until the tokens end.
- Every release note states the MCP protocol versions and clients it was tested with.
