# 导购程序的运行环境。只含系统依赖；ROS 用机器人自带的 /opt/ros，程序、模型、数据都从外面挂进来。
# 基础镜像、换源方式和依赖范围与智元《在容器中开发》一致，去掉了用不到的 OpenCV 编译和 CUDA。
ARG BASE=ngc.nju.edu.cn/nvidia/l4t-base:r36.2.0
FROM ${BASE}
ARG MIRROR=http://mirrors.aliyun.com

ENV DEBIAN_FRONTEND=noninteractive TZ=Asia/Shanghai LANG=C.UTF-8

RUN for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do \
      [ -f "$f" ] || continue; \
      sed -i -E \
        -e "s@https?://ports\.ubuntu\.com/ubuntu-ports@$MIRROR/ubuntu-ports@g" \
        -e "s@https?://(archive|security)\.ubuntu\.com/ubuntu@$MIRROR/ubuntu@g" "$f"; \
    done; \
    f=/etc/apt/sources.list.d/nvidia-l4t-apt-source.list; [ ! -f "$f" ] || sed -i -E 's@^[[:space:]]*deb@# deb@' "$f"; \
    apt-get update && apt-get install -y --no-install-recommends \
      tini tzdata ca-certificates \
      python3 python3-numpy python3-yaml python3-lark python3-packaging python3-setuptools python3-empy python3-catkin-pkg python3-netifaces \
      libspdlog1 libtinyxml2-9 libyaml-0-2 libconsole-bridge1.0 liblttng-ust1 libpython3.10 \
      build-essential cmake python3-dev && \
    ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && \
    rm -rf /var/lib/apt/lists/*

ENTRYPOINT ["/usr/bin/tini", "-s", "--"]
CMD ["sleep", "infinity"]
