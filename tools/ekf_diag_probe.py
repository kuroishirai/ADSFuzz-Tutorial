"""Debug helper: summarise Autoware ekf_localizer diagnostics for N seconds.
   ROS_DOMAIN_ID=<worker domain> python3 tools/ekf_diag_probe.py [seconds]"""
import collections, sys, time
import rclpy
from rclpy.node import Node
from diagnostic_msgs.msg import DiagnosticArray

KEYS = ["twist_queue_size", "twist_delay_time", "twist_delay_time_threshold",
        "twist_mahalanobis_distance", "twist_mahalanobis_distance_threshold",
        "pose_delay_time", "pose_mahalanobis_distance", "twist_no_update_count"]
rclpy.init(); n = Node("ekf_diag_probe"); warns = []; total = collections.Counter()

def cb(m):
    for s in m.status:
        if s.name.endswith("ekf_localizer"):
            lvl = s.level if isinstance(s.level, int) else s.level[0]
            total[lvl] += 1
            if lvl != 0:
                warns.append((s.message, {kv.key: kv.value for kv in s.values}))

n.create_subscription(DiagnosticArray, "/diagnostics", cb, 100)
t0 = time.time(); dur = float(sys.argv[1]) if len(sys.argv) > 1 else 20
while time.time() - t0 < dur:
    rclpy.spin_once(n, timeout_sec=0.1)
print("levels", dict(total), "nwarn", len(warns))
for msg, kv in warns[:10]:
    print(msg, {k: kv.get(k) for k in KEYS})
