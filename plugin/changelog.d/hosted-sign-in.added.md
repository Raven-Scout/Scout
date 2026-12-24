- **People can sign in to a hosted Scout MCP server** (`engine/scout/mcp_sign_in.py`). With a `sign_in`
  block in the accounts file, someone you invited adds the server's plain URL (`https://<host>/mcp`) to
  Claude, signs in with your OAuth provider, and reads only their own account's vault. You link each
  person by the provider's id for them, never by email address or username, and revoking the link stops
  their next request. The server only checks the provider's access tokens: signature, issuer, audience
  and times. With sign-in on, a token in the URL is no longer taken; tokens in a header still are.
  The logs tell people on one account apart by a short hash. Needs the engine's new `sign-in` extra. A
  server without `sign_in` works as before. See `docs/mcp-server.md`.
