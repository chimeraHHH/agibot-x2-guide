"""机器人适配层的公共数据结构。编排层只认这里的字段，不认 ROS。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# PncTaskResponse.TASK_STATUS（SDK v1.1.0 定义）
UNKNOWN, RUNNING, FAILED, PAUSED, FINISHED = 0, 1, 2, 3, 4
BLOCK = {10, 11, 12, 13}
BLOCK_HUMAN = {14, 15, 16}
LOCAL_FAIL, PATH_BLOCK = 17, 18
RECOVERING = {20, 21, 23, 24}
RECOVER_FAIL = {22, 25}
GOAL_WAIT, GOAL_ABORT = 30, 31
STATUS_NAME = {
    0: "未知", 1: "执行中", 2: "失败", 3: "已暂停", 4: "已完成", 10: "受阻", 11: "旋转受阻", 12: "轨迹受阻", 13: "控制受阻",
    14: "旋转被行人挡住", 15: "轨迹被行人挡住", 16: "控制被行人挡住", 17: "局部规划失败", 18: "全局路径不通", 20: "全局恢复中",
    21: "局部恢复中", 22: "恢复超时", 23: "探索恢复", 24: "探索成功", 25: "探索失败", 30: "目标被占仍在尝试", 31: "目标被占已放弃",
}
START, STOP, PAUSE, RESUME, QUERY = 1, 2, 3, 4, 5
ACTION_NAME = {1: "开始", 2: "停止", 3: "暂停", 4: "恢复", 5: "查询"}

# 可以导航的运控模式（官方：需处于稳定站立或走跑）
WALKABLE = {"STAND_DEFAULT", "LOCOMOTION_DEFAULT"}
OWN = ("", "pnc", "x2shop", "interaction", "interaction_slave", "mc")  # 不是人在操控的输入源；其余一律当作有人接管


@dataclass
class Pose:
    x: float
    y: float
    yaw: float
    t: float = 0.0

    def to(self, x, y) -> float:
        return math.hypot(self.x - x, self.y - y)


@dataclass
class Person:
    """机器人坐标系：x 向前，y 向左，单位米。"""

    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    key: str = ""

    @property
    def distance(self) -> float:
        return math.hypot(self.x, self.y)

    @property
    def closing(self) -> float:
        """朝机器人靠近的速度，正数为靠近。"""
        d = self.distance or 1e-6
        return -(self.x * self.vx + self.y * self.vy) / d


@dataclass
class Health:
    level: str = "ok"  # ok / warn / hot 过温先歇 / nowalk 不能走 / stop 停机
    text: str = ""
    codes: tuple = ()


@dataclass
class State:
    """适配层持续刷新的最新状态，时间均为服务时钟（秒）。"""

    pose: Pose | None = None
    battery: int | None = None
    charging: bool = False
    mode: str = ""
    source: str = ""  # 当前控制机器人的输入源
    body: int = 0  # 6=摔倒（文档值）；2/3=躺倒
    slam: int = 0  # 3=定位中
    map_id: str = ""
    map_name: str = ""
    task_state: int = 0  # task_master main_state
    system: str = ""  # 系统模式，例如 Business、Develop_Audio_ROS
    health: Health = field(default_factory=Health)
    people: list = field(default_factory=list)
    people_t: float = -1e9
    follower: bool | None = None  # 后方有没有跟着的顾客；None=没有这个传感器
    follower_t: float = -1e9
    seen: dict = field(default_factory=dict)  # 话题名 → 最近一次收到的时间
    speed: float = 0.0


class Robot:
    """适配层接口。所有方法都不阻塞；结果以事件形式从 poll() 返回。"""

    def __init__(self, site=None):
        self.site = site or {}
        self.state = State()

    def poll(self) -> list[dict]:
        raise NotImplementedError

    def nav(self, action: int, task: dict) -> None:
        raise NotImplementedError

    def gesture(self, name: str) -> None: ...

    def face(self, name: str) -> None: ...

    def light(self, name: str) -> None: ...

    def volume(self, value: int) -> None: ...

    def relocalize(self, pose=None) -> None:
        """在当前地图里重新找位置。pose 是估计位置 (x, y, 朝向)，不给就用建图起点。"""

    def mapping(self, on: bool, name: str = "") -> None:
        """开始建图；on=False 时停止并按 name 保存。"""

    def fetch_map(self, name: str) -> None:
        """按名字取已保存的地图，结果以 {"type": "map"} 事件返回。"""

    def stand(self) -> None: ...

    def close(self) -> None: ...
