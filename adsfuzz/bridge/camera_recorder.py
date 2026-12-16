"""Record a ROS 2 image topic to MP4 (run with the ROS python, not the adsfuzz venv).

    /usr/bin/python3 camera_recorder.py --topic /sensing/camera/traffic_light/image_raw \
        --out camera.mp4 [--fps 10]

Started by ``Stack`` when ``record_camera: true`` (AWSIM).  Frames are written as they
arrive (throttled to --fps); SIGINT/SIGTERM closes the file cleanly.
"""
import argparse
import signal
import sys
import time

import cv2
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", default="/sensing/camera/traffic_light/image_raw")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=float, default=10.0)
    ap.add_argument("--width", type=int, default=960)
    a = ap.parse_args()

    rclpy.init()
    node = Node("adsfuzz_camera_recorder")
    state = {"writer": None, "last": 0.0, "n": 0, "stop": False}

    def on_image(msg: Image):
        now = time.time()
        if now - state["last"] < 1.0 / a.fps:
            return
        state["last"] = now
        buf = np.frombuffer(msg.data, dtype=np.uint8)
        ch = 3 if msg.encoding in ("rgb8", "bgr8") else 4 if msg.encoding in ("rgba8", "bgra8") else 1
        img = buf.reshape(msg.height, msg.step // ch if ch else msg.width, ch)[:, : msg.width]
        if msg.encoding.startswith("rgb"):
            img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR if ch == 3 else cv2.COLOR_RGBA2BGR)
        elif ch == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        elif ch == 1:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        h, w = img.shape[:2]
        if w > a.width:
            img = cv2.resize(img, (a.width, int(h * a.width / w)))
        if state["writer"] is None:
            state["writer"] = cv2.VideoWriter(a.out, cv2.VideoWriter_fourcc(*"mp4v"), a.fps,
                                              (img.shape[1], img.shape[0]))
        cv2.putText(img, f"{msg.header.stamp.sec % 100000}.{msg.header.stamp.nanosec // 10**8}",
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        state["writer"].write(img)
        state["n"] += 1

    node.create_subscription(Image, a.topic, on_image, qos_profile_sensor_data)

    def _stop(*_):
        state["stop"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    while not state["stop"]:
        rclpy.spin_once(node, timeout_sec=0.1)
    if state["writer"] is not None:
        state["writer"].release()
    print(f"[camera_recorder] wrote {state['n']} frames to {a.out}", flush=True)
    node.destroy_node()
    rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
