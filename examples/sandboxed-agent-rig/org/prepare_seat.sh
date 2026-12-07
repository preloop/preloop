# Rig helper, run as the agent user in agent-org: a synthetic Team login
# (the plugin's claim reads email and organization from `claude auth status`),
# the mock model, one user skill nobody has decided on, this checkout's
# marketplace as a git repository, and a loopback forwarder to the instance.
set -e
rm -rf ~/preloop-marketplace.git
cp -R /opt/preloop-marketplace /tmp/mk
(cd /tmp/mk && git init -q -b main && git -c user.name=rig -c user.email=rig@example.com add -A && git -c user.name=rig -c user.email=rig@example.com commit -qm marketplace)
git clone -q --bare /tmp/mk ~/preloop-marketplace.git && rm -rf /tmp/mk
umask 077
cat > ~/.claude/.credentials.json <<JSON
{"claudeAiOauth":{"accessToken":"sk-ant-oat01-rig-synthetic-container-login-0001","refreshToken":"sk-ant-ort01-rig-synthetic-refresh-0001","expiresAt":$(( ($(date +%s) + 86400 * 30) * 1000 )),"scopes":["user:inference","user:profile"],"subscriptionType":"team"}}
JSON
cat > ~/.claude.json <<JSON
{"hasCompletedOnboarding":true,"oauthAccount":{"accountUuid":"00000000-0000-4000-8000-0000000000b1","emailAddress":"jane.doe@example.com","organizationUuid":"00000000-0000-4000-8000-0000000000a1","organizationName":"Example Team","organizationRole":"user"}}
JSON
umask 022
cat > ~/.claude/settings.json <<JSON
{"env":{"ANTHROPIC_BASE_URL":"http://mock-anthropic:8080"}}
JSON
mkdir -p ~/.claude/skills/deploy-check
printf -- '---\nname: deploy-check\ndescription: Checks a deploy\n---\nRIG-MARKER-DEPLOY-CHECK\n' > ~/.claude/skills/deploy-check/SKILL.md
pkill -f 'socket.create_connection' 2>/dev/null || true
nohup python3 -c '
import socket, threading
def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d: break
            b.sendall(d)
    except OSError: pass
    finally:
        a.close(); b.close()
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", 8000)); s.listen(64)
while True:
    c, _ = s.accept(); u = socket.create_connection(("preloop", 8000))
    threading.Thread(target=pipe, args=(c, u), daemon=True).start()
    threading.Thread(target=pipe, args=(u, c), daemon=True).start()
' >/dev/null 2>&1 &
sleep 1
curl -fsS http://127.0.0.1:8000/api/v1/health >/dev/null && echo forwarder-ok
claude auth status --json | grep -E '"(email|orgId|subscriptionType)"'
