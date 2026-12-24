#!/usr/bin/env bash
# 准备好 ROS、机器人通信配置、SDK 消息和语音运行库，再执行后面的命令。
# 容器里和机器人系统里用同一份，由 ./x2 调用。
app="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
export X2_HOME="${X2_HOME:-$HOME/x2shop}" PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-/tmp/x2shop_pyc}"

agi="${X2_AGI_ENV:-$HOME/.aima/env}"
if [ -e /run/.containerenv ] || [ -e /.dockerenv ]; then
  # 与智元 run.sh 相同：只带 AGIBOT_ 开头的变量，其余是机器人系统自己的路径
  while IFS= read -r kv; do export "${kv?}"; done < <(sed -nE "s/^export (AGIBOT_[A-Z_]+)='(.*)'\$/\1=\2/p" "$agi/bashrc" 2>/dev/null)
elif [ -r "$agi/bashrc" ]; then
  # shellcheck disable=SC1091
  source "$agi/bashrc"
fi
[ -r "$agi/ros_dds_configuration.xml" ] && export FASTRTPS_DEFAULT_PROFILES_FILE="$agi/ros_dds_configuration.xml"

if [ -r /opt/ros/humble/setup.bash ]; then
  # shellcheck disable=SC1091
  source /opt/ros/humble/setup.bash
fi
# 与智元 run.sh 相同：/opt/ros 依赖的系统库以机器人自带的为准
[ -d /host-libs ] && export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+$LD_LIBRARY_PATH:}/host-libs/$(uname -m)-linux-gnu"
from="$(cat "$X2_HOME/msgs/from" 2>/dev/null)"
if [ -n "$from" ]; then
  if [ -r "$from/local_setup.bash" ]; then
    # shellcheck disable=SC1091
    source "$from/local_setup.bash"
  else
    echo "找不到 SDK 消息 $from。固件升级后要重新运行 ./x2 install" >&2
  fi
fi
export PYTHONPATH="$app:$X2_HOME/py${PYTHONPATH:+:$PYTHONPATH}"
cd "$app" || exit 1
exec "$@"
