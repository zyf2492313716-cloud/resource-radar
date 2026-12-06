#!/bin/bash
# 资源雷达一键安装：装本地服务、开机自启、生成 MCP 配置。
# 用法：./install.sh            安装或重装
#       ./install.sh --uninstall 停止并移除自启

set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="$SKILL_DIR/scripts/radar_service.py"
MCP="$SKILL_DIR/scripts/radar_mcp.py"
LABEL="com.zyf.resource-radar"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DATA_DIR="$HOME/Library/Application Support/ResourceRadar"
MCP_DIR="$HOME/.config/resource-radar"

PY=""
for candidate in /usr/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then PY="$candidate"; break; fi
done
if [ -z "$PY" ]; then
  echo "没找到 python3，先装一个再来。"
  exit 1
fi

PORT="$("$PY" - <<PY
import json
from pathlib import Path
cfg = json.loads(Path("$SKILL_DIR/config.json").read_text("utf-8"))
print(int(cfg.get("local_port", 8791)))
PY
)"

stop_service() {
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  if [ -f "$PLIST" ]; then launchctl unload -w "$PLIST" 2>/dev/null || true; fi
  for pid in $(lsof -ti "tcp:$PORT" 2>/dev/null || true); do
    if ps -p "$pid" -o command= 2>/dev/null | grep -q "radar_service.py"; then
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      if ps -p "$pid" >/dev/null 2>&1; then kill -9 "$pid" 2>/dev/null || true; fi
    fi
  done
  sleep 1
}

if [ "${1:-}" = "--uninstall" ]; then
  stop_service
  rm -f "$PLIST"
  echo "已停止资源雷达服务，数据保留在 $DATA_DIR。"
  exit 0
fi

mkdir -p "$DATA_DIR/logs" "$HOME/Library/LaunchAgents" "$MCP_DIR"
chmod +x "$SERVICE" "$MCP" "$SKILL_DIR/scripts/radar.py" 2>/dev/null || true

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$SERVICE</string>
  </array>
  <key>WorkingDirectory</key><string>$SKILL_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>RESOURCE_RADAR_HOME</key><string>$DATA_DIR</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StandardOutPath</key><string>$DATA_DIR/logs/service.log</string>
  <key>StandardErrorPath</key><string>$DATA_DIR/logs/service.log</string>
</dict>
</plist>
PLIST_EOF

stop_service
launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || true
sleep 1
if ! launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  launchctl load -w "$PLIST" 2>/dev/null || true
  sleep 1
fi
if ! launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "LaunchAgent 没能加载，先用 plutil -lint 检查 plist：$PLIST"
  exit 1
fi

ok=""
for _ in $(seq 1 40); do
  sleep 0.5
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    ok="yes"
    break
  fi
done

cat > "$MCP_DIR/mcp.json" <<MCP_EOF
{
  "mcpServers": {
    "resource-radar": {
      "command": "$PY",
      "args": ["$MCP"]
    }
  }
}
MCP_EOF

echo
if [ -z "$ok" ]; then
  echo "服务已注册，但健康检查没通过。看日志："
  echo "  tail -30 \"$DATA_DIR/logs/service.log\""
  exit 1
fi

echo "资源雷达已就绪"
echo "本地接口  http://127.0.0.1:$PORT"
echo "数据目录  $DATA_DIR"
echo "MCP 配置  $MCP_DIR/mcp.json"
echo
echo "命令行试一下："
echo "  $PY \"$SKILL_DIR/scripts/radar.py\" hunt \"metagenomics\" --limit 3"
