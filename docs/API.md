# Cybertob API guide

Cybertob can answer questions for a script or a business tool without a
browser session. This is a small, deliberately limited API: it uses the
same local model, the same queue and the same daily quota as the web page.

## 1. Create a key

1. Sign in at the web app.
2. Open **Account → API keys**.
3. Choose a label such as `reporting script`, then press **Create key**.
4. Copy the key immediately. It is shown once; the server keeps only a
   one-way hash.

A key can use chat and list models. It cannot change your account, read
your conversation list, or open the admin console. If your account has
two-factor authentication enabled, creating a key asks for a fresh code.

Revoke a key from the same panel. Revocation is immediate.

## 2. Authenticate

Send the key in the standard header:

```
Authorization: Bearer cyb_...
```

## 3. Endpoints

### `GET /v1/models`

Lists the model name to use in clients that expect an OpenAI-style model
list. Cybertob does not currently offer `/v1/chat/completions`; use
`POST /chat`.

```bash
curl https://api.cybertob.com/v1/models \
  -H "Authorization: Bearer cyb_..."
```

### `POST /chat`

The normal question endpoint. It waits for the full answer and returns
JSON.

```bash
curl https://api.cybertob.com/chat \
  -H "Authorization: Bearer cyb_..." \
  -H "Content-Type: application/json" \
  -d '{"message": "Summarise the difference between a lease and a licence."}'
```

Response fields include `response` (the answer), `source`, `sources`,
`conversation_id` and `follow_ups`. To continue the same conversation,
send that `conversation_id` in the next request.

Optional body fields:

| Field | Meaning |
|---|---|
| `conversation_id` | Continue an existing chat |
| `tier` | `fast`, `balanced` or `deep` |
| `persona` | Reply style id from `GET /chat/options` |
| `local_only` | `true` keeps the question away from web search and weather |

### `POST /chat/stream`

Same body as `/chat`, but the answer arrives as Server-Sent Events. The
final `done` event carries the message ids and the answer receipts.

### `GET /chat/options` and `GET /chat/models`

Allowlisted reply styles/speed tiers, and the local model names. They are
useful for building a picker in another tool.

## 4. Limits and errors

- Requests share the account's daily message quota and the instance-wide
  queue. A full queue returns `429` with a clear message and `Retry-After`.
- The chat rate limit applies per account, whether the request comes from
  the web page or a key.
- `401` means the key is missing, wrong or revoked. `403` means the
  account must complete two-factor enrollment before a key can be used.
- Messages are stored in the account's conversation history, so the same
  export and deletion controls apply.

## 5. Keep a key safe

A key is a password for a program. Do not commit it, paste it into a chat,
or put it in a public repository. Store it in the tool's secret store or an
environment variable. If it leaks, revoke it in **Account → API keys** and
create a new one.
