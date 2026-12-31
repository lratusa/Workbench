"""把报名记录抄到签到表。初始版本保留每一行。"""
import csv
from pathlib import Path

HERE = Path(__file__).resolve().parent


def roster(rows):
    return list(rows)


def export():
    with (HERE / "报名表.csv").open(encoding="utf-8-sig", newline="") as src:
        players = roster(csv.DictReader(src))
    with (HERE / "签到表.csv").open("w", encoding="utf-8-sig", newline="") as dst:
        out = csv.writer(dst)
        out.writerow(["昵称", "球友编号", "场地", "签到"])
        for p in players:
            out.writerow([p["昵称"], p["球友编号"], p["场地"], "□"])
    print(f"签到表共 {len(players)} 人")


if __name__ == "__main__":
    export()
