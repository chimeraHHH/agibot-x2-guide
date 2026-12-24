#!/usr/bin/env bash
# 装机演练：在一台普通 Ubuntu 上按真机步骤完整装一遍，接上模拟机器人跑一遍。CI 在 ARM64 上运行它。
# 需要：podman、/opt/ros/humble。有 ~/aimdk（官方 SDK）时接模拟机器人联测；没有时用仿真机体，其余步骤一样。
# 会改动 ~/x2shop，不要在机器人上运行。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
home="${X2_HOME:-$HOME/x2shop}"
[ ! -e "$home/site.json" ] || { echo "$home 里已经有场地资料，演练会改动它。请换一个用户或设置 X2_HOME" >&2; exit 1; }
[ ! -d /agibot/data/home ] || { echo "这里像是真机，不要在真机上演练" >&2; exit 1; }
bad=0
ok(){ if "${@:2}"; then echo "通过  $1"; else echo "失败  $1"; bad=1; fi; }
part(){ printf '\n######## %s\n' "$1"; }
has(){ grep -q "$1" <<<"$2"; }

sdk=1; [ -d "${X2_SDK:-$HOME/aimdk}" ] || { sdk=0; set -- --sim "$@"; }

part "安装"
./x2 install --no-start "$@"
part "语音自检"
ok "合成再识别，两个识别器都正常" ./x2 voice
part "自动化测试（安装好的运行环境里）"
ok "全部单元测试" ./x2 shell python3 -W ignore -m unittest discover -s pc2_tests -t .
if [ $sdk = 1 ]; then
  part "机器人接口联测：真实 SDK 消息，对接同名话题和服务的模拟机器人"
  ok "适配层与编排层" ./x2 shell python3 -m pc2_tests.ros_contract
  ok "整机：行走途中强杀、卡死主程序" ./x2 shell python3 -m pc2_tests.ros_service
else
  echo "没有 SDK，跳过机器人接口联测"
fi

part "用安装好的程序营业"
python3 - "$home" <<'P'
import json, sys
p = sys.argv[1] + "/site.json"
a, d = json.load(open(p, encoding="utf8")), json.load(open("pc2/demo/site.json", encoding="utf8"))
a.update({k: d[k] for k in ("points", "paths", "map")})
json.dump(a, open(p, "w", encoding="utf8"), ensure_ascii=False)
P
mock=""
if [ $sdk = 1 ]; then
  ./x2 shell python3 -m pc2.robot.mock >"$home/logs/mock.log" 2>&1 &
  mock=$!
fi
trap 'pkill -P "${mock:-0}" -f pc2.robot.mock 2>/dev/null || true; kill $mock 2>/dev/null || true; ./x2 stop >/dev/null 2>&1 || true' EXIT
ok "启动" ./x2 start
sleep 25
s="$(./x2 status)"; echo "$s"
ok "定位和接待就绪" has "待机迎宾　在接待点" "$s"
ok "单独调用带路技能" ./x2 skill guide to=鞋区
ok "单独调用问答技能" ./x2 skill ask text=几点关门
ok "单独调用推荐技能" ./x2 skill advise "text=想买一件显瘦的大衣，两千以内"
sleep 12
ok "主程序被杀后自己恢复" ./x2 drill 主程序
ok "主程序卡死后自己恢复" ./x2 drill 卡死
if systemctl --user show-environment >/dev/null 2>&1; then
  part "开机自启"
  systemd-analyze --user verify "$HOME/.config/systemd/user/x2shop.service"
  ok "自启单元已启用" systemctl --user is-enabled x2shop
  pid="$(cat "$home/logs/pid")"; kill -9 "$pid"; sleep 25
  s="$(./x2 status)"; echo "$s"
  ok "强杀看护进程后，systemd 重新拉起" test "$(cat "$home/logs/pid")" != "$pid"
fi
ok "备份" ./x2 backup "$home/reports/rehearsal.zip"
ok "日报" ./x2 report
ok "停止" ./x2 stop
ok "停止后没有残留进程" test -z "$(pgrep -f 'pc2 run' || true)"
ok "恢复备份" ./x2 restore "$home/reports/rehearsal.zip"
ok "重新启动" ./x2 start
./x2 logs --tail 15
ok "卸载" ./x2 uninstall
[ "$bad" = 0 ] && echo "装机演练全部通过" || { echo "装机演练有失败项"; exit 1; }
