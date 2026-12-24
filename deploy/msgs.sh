#!/usr/bin/env bash
# 用机器人上配套的 SDK 编译 aimdk_msgs，结果放在 数据目录/msgs。由 ./x2 install 调用。
# 不动 ~/aimdk：那里归系统管理，固件升级会清掉。
set -euo pipefail
sdk="${1:?SDK 目录}"
out="$X2_HOME/msgs"
have(){ python3 -c 'import rclpy; from aimdk_msgs import msg, srv; msg.PncTaskRequest(), srv.PlayTts' 2>/dev/null; }

version="$(cat "$sdk/version" 2>/dev/null || echo 未知)"
if [ "$(cat "$out/version" 2>/dev/null)" = "$version" ] && have; then
  echo "SDK 消息已就绪（$version）"
  exit
fi
rm -rf "$out"
mkdir -p "$out"
if [ -d "$sdk/src/aimdk_msgs" ]; then
  echo "正在编译 SDK 消息（$version），机器人上要几分钟"
  if nice -n 10 bash -c 'cmake -S "$1/src/aimdk_msgs" -B "$2/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$2/install" -DBUILD_TESTING=OFF && cmake --build "$2/build" -j"${X2_JOBS:-4}" && cmake --install "$2/build"' _ "$sdk" "$out" >"$out/build.log" 2>&1; then
    # 单独用 cmake 装的包没有 colcon 的入口文件，补一个
    printf '%s\n' "export AMENT_PREFIX_PATH=\"$out/install\${AMENT_PREFIX_PATH:+:\$AMENT_PREFIX_PATH}\"" \
      "export LD_LIBRARY_PATH=\"$out/install/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}\"" \
      "export PYTHONPATH=\"$out/install/local/lib/python3.10/dist-packages:$out/install/lib/python3.10/site-packages\${PYTHONPATH:+:\$PYTHONPATH}\"" >"$out/install/local_setup.bash"
    echo "$out/install" >"$out/from"
    # shellcheck disable=SC1091
    source "$out/install/local_setup.bash"
    if have; then
      echo "$version" >"$out/version"
      rm -rf "$out/build"
      echo "SDK 消息编译完成"
      exit
    fi
  fi
  echo "没有编译成功，日志在 $out/build.log" >&2
  grep -iE "error|no module|not found" "$out/build.log" | grep -v "MSG files\|_error" | head -5 >&2 || true
fi
# 退一步：用官方教程里 colcon build 出来的那份
if [ -r "$sdk/install/local_setup.bash" ]; then
  set +u
  # shellcheck disable=SC1091
  source "$sdk/install/local_setup.bash"
  if have; then
    echo "$sdk/install" >"$out/from"
    echo "$version" >"$out/version"
    echo "改用 $sdk/install 里已编译的消息"
    exit
  fi
fi
echo "没有可用的 SDK 消息。请把和机器人固件同版本的 SDK 解压到 $sdk 后重试" >&2
exit 1
