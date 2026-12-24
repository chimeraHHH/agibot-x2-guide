#!/usr/bin/env bash
# 用机器人上配套的 SDK 编译 aimdk_msgs，结果放在 数据目录/msgs。由 ./x2 install 调用。
# 不动 ~/aimdk：那里归系统管理，固件升级会清掉。
set -euo pipefail
sdk="${1:?SDK 目录}"
out="$X2_HOME/msgs"
# 真的建一次订阅和服务才算数：SDK 自带的预编译库若和系统的 DDS 版本不合，导入正常，一收发就报错。
# 用单独的域号，不碰机器人正在跑的通信
have(){
  env -u FASTRTPS_DEFAULT_PROFILES_FILE ROS_DOMAIN_ID=77 ROS_LOCALHOST_ONLY=1 python3 -c '
import rclpy
from aimdk_msgs import msg, srv
rclpy.init()
n = rclpy.create_node("x2check")
n.create_subscription(msg.PncTaskRequest, "x2check", print, 1)
n.create_client(srv.PlayTts, "x2check_tts")' >/dev/null 2>&1
}
# 参数：源码目录。单独用 cmake 装的包没有 colcon 的入口文件，补一个
build(){
  rm -rf "$out/build" "$out/install"
  nice -n 10 bash -c 'cmake -S "$1" -B "$2/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$2/install" -DBUILD_TESTING=OFF && cmake --build "$2/build" -j"${X2_JOBS:-4}" && cmake --install "$2/build"' _ "$1" "$out" >"$out/build.log" 2>&1 || return 1
  printf '%s\n' "export AMENT_PREFIX_PATH=\"$out/install\${AMENT_PREFIX_PATH:+:\$AMENT_PREFIX_PATH}\"" \
    "export LD_LIBRARY_PATH=\"$out/install/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}\"" \
    "export PYTHONPATH=\"$out/install/local/lib/python3.10/dist-packages:$out/install/lib/python3.10/site-packages\${PYTHONPATH:+:\$PYTHONPATH}\"" >"$out/install/local_setup.bash"
  # shellcheck disable=SC1091
  (source "$out/install/local_setup.bash" && have)
}
finish(){
  echo "$1" >"$out/from"
  echo "$version" >"$out/version"
  rm -rf "$out/build" "$out/src"
  echo "$2"
  exit
}

version="$(cat "$sdk/version" 2>/dev/null || echo 未知)"
if [ "$(cat "$out/version" 2>/dev/null)" = "$version" ] && have; then
  echo "SDK 消息已就绪（$version）"
  exit
fi
rm -rf "$out"
mkdir -p "$out"
if [ -d "$sdk/src/aimdk_msgs" ]; then
  echo "正在编译 SDK 消息（$version），机器人上要几分钟"
  build "$sdk/src/aimdk_msgs" && finish "$out/install" "SDK 消息编译完成"
  if compgen -G "$sdk/src/aimdk_msgs/prebuilt_*" >/dev/null; then
    echo "SDK 自带的预编译消息和这台机器的通信库版本不合，改从源码编译，要多等一会儿"
    mkdir "$out/src"
    for f in "$sdk"/src/aimdk_msgs/*; do
      case "$f" in */prebuilt_*) ;; *) cp -r "$f" "$out/src/" ;; esac
    done
    build "$out/src" && finish "$out/install" "SDK 消息从源码编译完成"
  fi
  echo "没有编译成功，日志在 $out/build.log" >&2
  grep -iE "error|no module|not found" "$out/build.log" | grep -v "MSG files\|_error" | head -5 >&2 || true
fi
# 退一步：用官方教程里 colcon build 出来的那份
if [ -r "$sdk/install/local_setup.bash" ]; then
  set +u
  # shellcheck disable=SC1091
  source "$sdk/install/local_setup.bash"
  have && finish "$sdk/install" "改用 $sdk/install 里已编译的消息"
fi
echo "没有可用的 SDK 消息。请把和机器人固件同版本的 SDK 解压到 $sdk 后重试" >&2
exit 1
