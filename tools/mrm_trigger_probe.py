"""Debug helper: at each loss of Autoware's "autonomous" availability (-> MRM), print the
non-OK diagnostics seen in the preceding second.
    ROS_DOMAIN_ID=<worker domain> python3 tools/mrm_trigger_probe.py SECONDS"""
import sys, time, collections
import rclpy
from rclpy.node import Node
from diagnostic_msgs.msg import DiagnosticArray
from tier4_system_msgs.msg import OperationModeAvailability
ALWAYS = ("/adapi/node/manual", "/adapi/node/vehicle_door", "gyro_bias_scale_validator")
rclpy.init(); n = Node("trigger_probe"); recent = collections.deque(); trig = collections.Counter(); ex = {}; state = {"avail": None, "n": 0}
def d(m):
    now = time.time()
    for s in m.status:
        lvl = s.level if isinstance(s.level, int) else s.level[0]
        if lvl >= 1 and not s.name.startswith(ALWAYS):
            recent.append((now, lvl, s.name, s.message, {kv.key: kv.value for kv in s.values}))
    while recent and recent[0][0] < now - 1.0: recent.popleft()
def a(m):
    if state["avail"] is True and not m.autonomous:
        state["n"] += 1
        seen = {}
        for _, lvl, name, msg, kv in recent: seen[(lvl, name)] = (msg, kv)
        for k, v in seen.items():
            trig[k] += 1; ex.setdefault(k, v)
    state["avail"] = m.autonomous
n.create_subscription(DiagnosticArray, "/diagnostics", d, 500)
n.create_subscription(OperationModeAvailability, "/system/operation_mode/availability", a, 10)
t0 = time.time(); dur = float(sys.argv[1])
while time.time() - t0 < dur: rclpy.spin_once(n, timeout_sec=0.02)
print("availability drops:", state["n"])
for k, v in trig.most_common(15):
    print(v, k, repr(v and ex[k][0])[:160], str({kk: vv for kk, vv in ex[k][1].items() if "delay" in kk or "mahal" in kk or "rate" in kk or "time" in kk})[:400])
