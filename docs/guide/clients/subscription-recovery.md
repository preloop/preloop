# Recover a Claude subscription enrollment

If the gateway asks you to renew your Claude Code subscription credentials,
run:

```sh
preloop agents reconnect "Claude Code"
```

This command exists in CLI v1.0.2. It opens Claude sign-in and updates the
credential shared by the model families while preserving agent identity and
policies. If you already have a fresh local login, add `--from-local`.
Make one normal Claude request afterwards. If a previous onboarding attempt
reverted model routing, rerun `preloop agents onboard "Claude Code"` after
reconnecting.

Full onboarding with a workstation login requires a current access token.
If it has expired, open Claude Code once so it renews, then rerun onboarding.
Claude Code keeps the refresh grant. Preloop's SessionStart and
UserPromptSubmit hooks copy the newer access token, including on prompts
that use no tools. Older enrollments that already share a refresh grant can
still renew through the gateway and sync the result back to Claude Code.

To use a dedicated token, choose `--setup-token` during onboarding or reconnect.

```sh
preloop agents onboard "Claude Code" --setup-token
preloop agents reconnect "Claude Code" --setup-token
```

Claude Code opens a browser for one additional approval. Preloop stores the
resulting access token for gateway calls. It has a one-year lifetime and
carries no refresh grant. When it expires or the provider revokes it, the
gateway asks you to run the same reconnect command with `--setup-token`.

A server receiving only a reference to a failed shared credential cannot import
the fresh local login. It rejects that link with the reconnect command. A client
that presents a fresh payload can repair the shared secret in place. Healthy
shared credentials remain unchanged when attaching families, and consumed refresh
tokens cannot replace the live lineage.

Offboard recovers a rotating grant before deleting enrollment state. For a
dedicated setup token it removes the token from Preloop.
Use a CLI that records the selected local credential store. An explicitly selected
file login can be restored over SSH while Keychain is locked. If the store is unavailable, unlock Keychain or explicitly select the file with
`preloop agents sync-credentials "Claude Code"`. If local installation fails
after the server has sealed the grant, retry offboard on the same machine. Configuration backups
alone do not restore a refresh token that has already rotated.

Use offboard on the enrolled machine before removing a subscription model or
replacing its credential with a different one. The console keeps the model and
login available until hand-back completes.
