"""预测、账本、结算和回测（第 11、12 课）。

两本账分开：实时账本（prediction_signal_ledger）只收当下做出的预测；历史回放的成绩
另放 predict_replay_predictions，不进账本。所有取数只用可用时间早于预测时刻的数据。
"""

HORIZONS = (1, 5, 20)
TARGET = "回购公告可用后 {h} 个交易日，个股收益严格高于所属申万一级行业指数"


def target_text(horizon):
    return TARGET.format(h=horizon)
