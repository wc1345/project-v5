"""模型往返：提示长短对延迟的影响，以及输出长短的影响。"""
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\项目\1\src_v4")

import agent_v4  # noqa: E402


def 跑(标签, msgs, **kw):
    t = time.time()
    agent_v4.call_model(msgs, force=True, **kw)
    print(f"  {标签:28s} {time.time()-t:6.2f}s")


短 = "用一句话说你好"
长 = "你是助理。请严格按格式回答。" * 300          # ≈ 4500 字，接近 SYS 的长度
print("模型往返：")
跑("短提示，短回答", [{"role": "user", "content": 短}])
跑("长提示（4500 字），短回答", [{"role": "system", "content": 长},
                              {"role": "user", "content": 短}])
跑("短提示，要求长回答（300 字）", [{"role": "user", "content": "用 300 字介绍一下知识图谱"}])
跑("短提示，短回答（第二次）", [{"role": "user", "content": 短}])
