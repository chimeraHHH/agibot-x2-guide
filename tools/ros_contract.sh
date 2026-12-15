#!/usr/bin/env bash
# Disposable CI container only. Generate private test types, never vendor SDK files.
set -eo pipefail
cd "$(dirname "$0")/.."
[[ -e /.dockerenv && ! -e /home/agi/aimdk ]] || { echo "Requires a disposable Docker container"; exit 2; }
export ROS_LOCALHOST_ONLY=1 ROS_DOMAIN_ID=178
source /opt/ros/humble/setup.bash
ws=$(mktemp -d)
mkdir -p "$ws/src/aimdk_msgs"/{msg,srv}
pushd "$ws/src/aimdk_msgs"
cat > package.xml <<'END'
<package format="3">
<name>aimdk_msgs</name>
<version>0.0.0</version>
<description>CI-only type doubles</description>
<maintainer email="ci@example.invalid">CI</maintainer>
<license>UNLICENSED</license>
<buildtool_depend>ament_cmake</buildtool_depend>
<buildtool_depend>rosidl_default_generators</buildtool_depend>
<exec_depend>rosidl_default_runtime</exec_depend>
<depend>std_msgs</depend>
<depend>geometry_msgs</depend>
<depend>builtin_interfaces</depend>
<member_of_group>rosidl_interface_packages</member_of_group>
<export><build_type>ament_cmake</build_type></export>
</package>
END
cat > CMakeLists.txt <<'END'
cmake_minimum_required(VERSION 3.8)
project(aimdk_msgs)
find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(builtin_interfaces REQUIRED)
find_package(std_msgs REQUIRED)
find_package(geometry_msgs REQUIRED)
file(GLOB interfaces RELATIVE "${CMAKE_CURRENT_SOURCE_DIR}" "msg/*.msg" "srv/*.srv")
rosidl_generate_interfaces(${PROJECT_NAME} ${interfaces} DEPENDENCIES std_msgs geometry_msgs builtin_interfaces)
ament_package()
END
printf 'uint8 value\n' > msg/TestLevel.msg
cat > msg/Clip.msg <<'END'
string text
string domain
string trace_id
bool is_interrupted
aimdk_msgs/TestLevel priority_level
uint32 priority_weight
bool is_success
uint8 error_code
END
printf 'Clip tts_req\n---\nClip tts_resp\n' > srv/PlayTts.srv
sed -i 's/^Clip /aimdk_msgs\/Clip /' srv/PlayTts.srv
printf 'uint32 stream_id\naimdk_msgs/TestLevel audio_vad_state\nuint8[] audio_data\n' > msg/ProcessedAudioOutput.msg
printf 'aimdk_msgs/TestLevel state\n' > msg/PlayStateChange.msg
printf 'uint8 battery_remaining_capacity_percentage\n' > msg/PmuState.msg
printf 'uint8[] list\n' > msg/AlertCodeArray.msg
printf 'uint8[] diagnostics\n' > msg/DiagnosticInfoArray.msg
printf 'uint8 slam_state\nuint8 main_state\nuint64 loc_map_id\n' > msg/TaskMasterState.msg
printf 'builtin_interfaces/Time stamp\nbuiltin_interfaces/Time meas_stamp\nstring frame_id\n' > msg/TestHeader.msg
cat > msg/PncTaskRequest.msg <<'END'
aimdk_msgs/TestHeader header
uint8 task_type
uint8 task_request
uint8 pnc_mode
uint64 map_id
uint64 task_id
geometry_msgs/PoseStamped target_pose
float32 max_forward_speed
float64 target_pose_radius
END
printf 'uint8 task_type\nuint8 task_status\nuint64 task_id\nuint64 map_id\n' > msg/PncTaskResponse.msg
cd "$ws"
export MAKEFLAGS=-j2 CMAKE_BUILD_PARALLEL_LEVEL=2
colcon build --executor sequential
source install/local_setup.bash
popd
export X2_SDK_ROOT="$ws"
archive=$(python3 tools/pack_pc2.py --out "$ws/dist")
tar -xzf "$archive" -C "$ws/dist"
export X2_TEST_BUNDLE="$ws/dist/x2-guide-pc2"
(cd "$X2_TEST_BUNDLE" && ./x2 selftest && ./x2 check)
python3 -m tools.ros_contract
