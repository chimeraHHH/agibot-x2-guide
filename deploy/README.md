# 灵犀 X2 旗舰焕新版 · PC2 导购部署包

**0.3.0-rc.1 设备联调版**　目标为 X2 Ultra (new version) 开发计算单元 PC2，Linux ARM64、Python 3.10、ROS 2 Humble 和机器固件配套的 AimDK。已做 ARM64 软件验证，尚未到店或连接实体 X2。程序默认静止，默认关闭麦克风。请由现场授权操作员在设备监护和独立停机手段就绪后使用。

## 最短启动路径

1. 核对固件和 SDK，按[智元官方容器开发指南](https://x2-aimdk.agibot.com/zh-cn/latest/quick_start/container_dev.html)准备运行中的 `aimdk-dev` 容器，并在容器内构建匹配的 SDK。要有 `/opt/ros/humble/setup.bash` 与 `/home/agi/aimdk/install/local_setup.bash`。本项目不替换厂商镜像，不修改固件、DDS 配置、系统音量或机器人原生应用。
2. 把 [PC2 发布包](https://github.com/chimeraHHH/agibot-x2-guide/releases/tag/pc2-v0.3.0-rc.1) 的 `x2-guide-pc2-0.3.0-rc.1.tar.gz` 放到 PC2 的 `/home/agi/aimdk/`，在 PC2 终端运行以下命令。选择一个没有旧版本的目录，避免覆盖正在运行的版本。

```bash
cd /home/agi/aimdk
tar -xzf x2-guide-pc2-0.3.0-rc.1.tar.gz
cd x2-guide-pc2
./x2 deploy --rehearsal
```

3. 终端显示接口检查通过后，输入「你好」验证播报，再试「面试穿的深色外套，预算一千」「中码」「第二件」「再配个包，总价也不能超」「试穿外套」。演练时每句回复以“演练”开头，采用虚构数据，禁止导航。输入 `/quit` 退出。单纯运行 `./x2 deploy` 是无报价的接待与工单模式。

`./x2 deploy` 会进入现有 Podman 容器执行 `./x2 start`，自动加载 ROS 2 和 SDK，检查端点再启动。自定义容器名可传 `X2_CONTAINER=容器名`。若已在容器中，请从挂载目录执行 `./x2 start --rehearsal`。不要在 PC1、PC3 或 Mac 上执行设备启动。

## 运行模式与依赖

| 命令 | 在哪里执行、验证什么 |
|---|---|
| `./x2 selftest` | 无需 ROS 的独立回归，测试数据仅在测试进程存在。 |
| `./x2 check` | 校验配置并查询本机模型，未连接 ROS。可追加 `--site private/site.json` 和 `--routes private/routes.json`。 |
| `./x2 doctor` | 容器内只做运行环境及端点发现。追加 `--mic` 时检查语音模型与订阅端点。不发送播报或导航请求。 |
| `./x2 speak` | 容器内发出一句真实测试播报。服务返回成功不证明扬声器已出声，请现场核听。 |
| `./x2 deploy --rehearsal --mic --require-model` | 从 PC2 宿主机启动语音与模型联调。首次需网络和模型存储，未检测到 Qwen3 时拒绝启动。 |
| `./x2 deploy --site private/site.json --mic` | 使用店方资料，默认静止。检查商品与价格后再接待顾客。 |

### 本地模型

使用 [Qwen3 4B Instruct 2507](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M)，仅访问 `127.0.0.1:11439`，可通过 `--port` 选择现有 Ollama 端口。已在本机运行仿真版的团队可用现有模型，不需要把机器人接到公网。若允许使用开发机推理，从开发机用获准的 PC2 SSH 别名建立仅绑定回环地址的反向隧道。需确认现场允许顾客语句通过这段连接，PC2 与容器共享本机网络。

```bash
# 在开发机运行。将 PC2_HOST 换成已配置的目标别名
ssh -o ExitOnForwardFailure=yes -N -R 127.0.0.1:11439:127.0.0.1:11439 PC2_HOST
```

也可使用机上已有的 Ollama 和同名模型。本包不分发权重。未检测到模型时默认使用规则，运行中失联也会回退。模型只返回有限的语义字段，商品价格与库存说明从资料计算。不要在公共网络上暴露模型端口。

### 语音

`--mic` 是显式启用项。首次 `deploy --mic` 在容器内建立隔离环境，按 `deploy/asr.txt` 安装 Linux ARM64 的依赖，下载 Whisper base 权重。容器内需可用的 `python3-venv` 和 pip。可在容器内提前执行 `./x2 setup-asr`，准备好后运行时只读本机缓存。本程序不修改交互模式，需按[官方语音控制](https://x2-aimdk.agibot.com/zh-cn/latest/Interface/interactor/voice.html)和[交互模式说明](https://x2-aimdk.agibot.com/zh-cn/latest/faq/temp_works.html)核实该固件的唤醒、音频占用和麦克风权限。默认的原生语音系统可能同时应答。

降噪流来自 `/agent/process_audio_output`，按开始、过程和结束帧组成 16 kHz 单声道 PCM。识别器独立进程仅在内存中处理短句，不保留录音。播报经 `/aimdk_5Fmsgs/srv/PlayTts`，使用低于系统告警的任务优先级。识别期间、播报期间及紧随其后的抑制窗口可能漏听，语音停止不具备急停保障。

## 门店资料与工单

本地新建 `private/`，复制 `deploy/site.template.json` 为 `private/site.json`。模板中的占位值、过期日期和未审核状态会被拒绝。按真实审核结果设置 `approved`、审核人、三份有效期、公开口述方向、货号、整数元价格、库存快照和 FAQ。库存用 `listed`、`unknown`、`sold_out`。未知库存只作需核实的备选。主题 ID 见 `guide/language.py` 中的 `TOPICS`，口述指引以 S0 为起点。更新资料后停止服务并重新检查、启动。不要向公开仓库推送店方资料。

- `/welcome` 由接待员触发迎宾，`/next` 清除本轮偏好。单人会话在 90 秒无输入后于下一次交互前重置。
- `/list` 查看本机待接单，现场店员实际接手后输入 `/accept 1`（替换为工单编号）。仅当前顾客的当次工单回执会播报。存储在 `.local/staff.sqlite`，演练数据单独存放。与外部店员系统、支付、实时库存均未对接。
- 本机运行记录不保存原始语音或顾客对话。终端会显示回复、工单号、款号与运行状态。请按现场要求管理终端回显、模型服务和访问权限。

## 可选导航联调

[智元导航接口](https://x2-aimdk.agibot.com/zh-cn/latest/Interface/perception/navigation.html)和 [SLAM](https://x2-aimdk.agibot.com/zh-cn/latest/Interface/perception/SLAM.html) 均属选装。开始前检查固件权限、定位、锚点、现场净空、避障、人工接管和停机。先在隔离测试区进行无顾客联调。安全条件、真实停距和顾客跟随能力未经逐项验收时保持固定接待。

1. 默认不创建导航指令发布器。只有在正式门店资料上额外指定 `--routes private/routes.json` 才加载 PNC。根据 `deploy/routes.template.json` 建立私有记录。门店名须匹配，填入实测地图编号、地图坐标系下的米制位置与弧度朝向、带方向路段、审核人和有效期。`surveyed` 仅在实测确认后置为真。点位使用 S0、S1、可选 S2。`legs` 中每项为有序的两个点名，反向需要单独核准。禁止使用仿真坐标。
2. 先在容器内 `./x2 doctor --site private/site.json --routes private/routes.json`。检查 `/task_master/state`、`/slam/lidar_odom`、[电源](https://x2-aimdk.agibot.com/zh-cn/latest/Interface/hal/pmu.html)、[诊断与告警](https://x2-aimdk.agibot.com/zh-cn/latest/Interface/FASM/fault.html) 和 PNC 收发端点。字段或状态不匹配时保持静止。通过后在同一容器将 `doctor` 替换为 `start`，仍需顾客确认和操作员复核。
3. 每次只走一个核准直线路段。现场人员检查通道、顾客、目标和遥控接管状态，在顾客确认和播报结束后按终端指示于 15 秒内输入 `/go 目标点名`。只使用正常避障，不自动切换运动模式。`/pause`、`/resume`、`/stop` 只针对当前任务。程序不会在重启后自动续走。故障后须现场确认控制权、定位和实际停稳。
4. 回执须与地图和任务匹配。收到完成反馈后还需核对空闲状态、位置误差和短时静止。软件依赖遥测，不能保证设备收到了请求或已物理静止。通信中断、供电异常、程序被强行终止时须由监护人员独立接管。当前没有独立的人体跟随感知或相机驻足检测。

## 复验与来源

仓库的 [ARM64 自动检查](https://github.com/chimeraHHH/agibot-x2-guide/actions/workflows/pc2.yml) 在隔离的 ROS 2 Humble 网络中编译测试消息并收发服务、音频、定位与导航事件。测试消息只覆盖代码使用的字段，未验证厂商二进制、固件兼容性或执行效果。本包没有包含智元 SDK、接口测试替身、实测地图、模型权重或设备密码。开发时使用了 Codex、Python、SQLite、ROS 2、AimDK 官方文档、Ollama、Qwen3 和 faster-whisper。AI 生成内容需按参赛规则单独披露。
