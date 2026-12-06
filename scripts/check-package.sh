#!/usr/bin/env bash
set -euo pipefail
image=${1:?pass the image to smoke-test}
chart=charts/service-changelog-poc
tmp=$(mktemp -d)
state=$(docker volume create)
trap 'docker volume rm "$state" >/dev/null; rm -rf "$tmp"' EXIT

helm lint "$chart" --strict
helm package "$chart" -d "$tmp"
helm template digest "$tmp"/*.tgz > "$tmp/default.yaml"
helm template daily "$chart" --set fixture=false,post=true,oauth.secretName=model,slack.secretName=delivery \
  --set persistence.existingClaim=my-state,timeZone=Asia/Tokyo,image.repository=local/test,image.tag=custom \
  --set-string 'schedule=15 10 * * *' --set-file servicesJson=examples/rollout.json > "$tmp/custom.yaml"
helm template digest "$chart" -f examples/discord-values.yaml > "$tmp/discord.yaml"
/usr/bin/python3 - "$tmp" "$chart" <<'PY'
import json, pathlib, sys, yaml
tmp, chart = map(pathlib.Path, sys.argv[1:])
for name in ("default", "custom"):
    docs = {doc["kind"]:doc for doc in yaml.safe_load_all((tmp / f"{name}.yaml").read_text())}
    cron = docs["CronJob"]["spec"]
    pod = cron["jobTemplate"]["spec"]["template"]["spec"]
    container, = pod["containers"]
    args = container["args"]
    volumes = {v["name"]:v for v in pod["volumes"]}
    mounts = {v["name"]:v["mountPath"] for v in container["volumeMounts"]}
    config = docs["ConfigMap"]
    expected_config = "services.json" if name == "default" else "examples/rollout.json"
    assert json.loads(config["data"]["services.json"]) == json.loads(pathlib.Path(expected_config).read_text())
    assert volumes["config"]["configMap"]["name"] == config["metadata"]["name"]
    assert args[args.index("--config")+1] == mounts["config"] + "/services.json"
    assert args[args.index("--state")+1] == mounts["state"] + "/monitor.sqlite"
    assert cron["suspend"] and cron["concurrencyPolicy"] == "Forbid"
    if name == "default":
        version = yaml.safe_load((chart / "Chart.yaml").read_text())["appVersion"]
        assert container["image"] == f"ghcr.io/kurotch-homelab/service-changelog-poc:{version}"
        assert set(args[-2:]) == {"--dry-run", "--fixture"} and "env" not in container
        assert volumes["state"]["persistentVolumeClaim"]["claimName"] == docs["PersistentVolumeClaim"]["metadata"]["name"]
    else:
        assert "--post" in args and "--fixture" not in args
        assert container["image"] == "local/test:custom"
        assert volumes["state"]["persistentVolumeClaim"]["claimName"] == "my-state"
        assert "PersistentVolumeClaim" not in docs
        assert (cron["schedule"], cron["timeZone"]) == ("15 10 * * *", "Asia/Tokyo")
        assert {e["name"]:e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"]} == {
            "CLAUDE_CODE_OAUTH_TOKEN":"model", "SLACK_WEBHOOK_URL":"delivery"}
cron = next(d for d in yaml.safe_load_all((tmp / "discord.yaml").read_text()) if d["kind"] == "CronJob")
container, = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
assert "--post" in container["args"]
refs = {e["name"]:e["valueFrom"]["secretKeyRef"] for e in container["env"]}
assert refs == {key: {"name": name, "key": key} for key, name in [
    ("CLAUDE_CODE_OAUTH_TOKEN", "changelog-model"), ("DISCORD_WEBHOOK_URL", "changelog-discord"),
    ("DISCORD_ACTION_WEBHOOK_URL", "changelog-discord-actions")]}
print("Packaged defaults and live overrides match image, config, credentials and state mounts.")
PY

opts=(--rm --read-only --tmpfs /tmp:rw,exec --cap-drop ALL --security-opt no-new-privileges -v "$state:/data")
docker run "${opts[@]}" --network none -v "$PWD/services.json:/config/services.json:ro" \
  "$image" --config /config/services.json --fixture --dry-run > "$tmp/preview"
grep -m1 'サービス更新' "$tmp/preview"
docker run "${opts[@]}" --network none --entrypoint python3 "$image" -c \
 'import os, sqlite3; assert os.getuid() == 1000; sqlite3.connect("/data/probe.sqlite").execute("CREATE TABLE probe (n)")'
docker run "${opts[@]}" --network none --entrypoint python3 "$image" -c \
 'import sqlite3; assert sqlite3.connect("/data/probe.sqlite").execute("SELECT * FROM probe").fetchall() == []'
docker run "${opts[@]}" "$image" --claude-version
