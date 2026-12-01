# Recover a Claude subscription enrollment

If native Claude works but the gateway reports `invalid_grant`, keep the
existing enrollment and run:

```sh
preloop agents reconnect "Claude Code" --from-local
```

This command exists in CLI v1.0.2. It updates the credential shared by the
model families without changing the agent identity or policies. Make one normal
Claude request afterwards. If a previous onboarding attempt reverted model
routing, rerun `preloop agents onboard "Claude Code"` after reconnecting.

If native Claude also cannot authenticate, run `claude auth login --claudeai`
first. Do not repeatedly retry a rejected refresh token. Keep credential files
private; support only needs the error message.

Full onboarding with a workstation login requires a current access token.
If it has expired, open Claude Code once so it renews, then rerun onboarding.
The gateway receives the access token and expiry. Claude keeps the refresh
token. Hooks or `preloop agents sync-credentials "Claude Code"` publish
subsequent access tokens. A separately issued gateway grant supports
unattended use.

A server receiving only a reference to a failed shared credential cannot import
the fresh local login. It rejects that link with the reconnect command. A client
that presents a fresh payload can repair the shared secret in place. Healthy
shared credentials remain unchanged when attaching families, and consumed refresh
tokens cannot replace the live lineage.

Offboard must recover the current credential before deleting enrollment state.
Use a CLI that records the selected local credential store. An explicitly selected
file login can be restored over SSH while Keychain is locked. If the store is unavailable, unlock Keychain or explicitly select the file with
`preloop agents sync-credentials "Claude Code"`. If local installation fails
after the server has sealed the grant, retry offboard on the same machine. Configuration backups
alone do not restore a refresh token that has already rotated.

Use offboard on the enrolled machine before removing a subscription model or
replacing its credential with a different one. The console keeps the model and
login available until hand-back completes.
