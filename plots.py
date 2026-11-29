"""Графики к работе № 2 по results/lab2.json (сначала запустить experiments.py)."""
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")
STYLE = {"central": dict(color="#2F6690", marker="o", label="Централизованная диспетчеризация"),
         "cnp": dict(color="#D1495B", marker="s", label="Контрактная сеть")}

plt.rcParams.update({"font.family": "Arial", "font.size": 10, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.grid": True, "grid.alpha": 0.3,
                     "figure.dpi": 150})


def line(ax, s, metric, xscale=1.0, xs=None):
    xs = xs or [r["param"] * xscale for r in s["rows"]]
    for mode in ("central", "cnp"):
        m = [r[mode][metric][0] for r in s["rows"]]
        e = [r[mode][metric][1] for r in s["rows"]]
        ax.errorbar(xs, m, yerr=e, capsize=3, lw=1.6, ms=5, **STYLE[mode])


def fig(name, panels, title=None):
    f, axes = plt.subplots(1, len(panels), figsize=(9.6, 3.5))
    for ax, (s, metric, xl, yl, kw) in zip(axes, panels):
        line(ax, s, metric, **kw)
        ax.set_xlabel(xl)
        ax.set_ylabel(yl)
    axes[0].legend(frameon=False, fontsize=9)
    f.tight_layout()
    path = os.path.join(RES, f"{name}.png")
    f.savefig(path)
    plt.close(f)
    return path


def main():
    with open(os.path.join(RES, "lab2.json"), encoding="utf-8") as fh:
        d = json.load(fh)
    load, scale, loss, delay, speed = (d[k] for k in ("load", "scale", "loss", "delay", "speed"))
    printers = [r["param"] * 3 for r in scale["rows"]]

    fig("fig_load", [
        (load, "J1_in_time", "Интенсивность потока, заявок/ч на 3 принтера", "J1 — доля заявок в срок", {}),
        (load, "J2_mean_flow", "Интенсивность потока, заявок/ч на 3 принтера", "J2 — среднее время, мин", {}),
    ])
    fig("fig_scale", [
        (scale, "J3_msgs_per_done", "Число принтеров", "J3 — сообщений на заявку", {"xs": printers}),
        (scale, "J1_in_time", "Число принтеров", "J1 — доля заявок в срок", {"xs": printers}),
    ])
    fig("fig_loss", [
        (loss, "J1_in_time", "Доля потерянных сообщений, %", "J1 — доля заявок в срок", {"xscale": 100}),
        (loss, "J2_mean_flow", "Доля потерянных сообщений, %", "J2 — среднее время, мин", {"xscale": 100}),
    ])
    fig("fig_delay", [
        (delay, "mean_coord_time", "Задержка доставки δ, мин", "Время координации, мин", {}),
        (delay, "J1_in_time", "Задержка доставки δ, мин", "J1 — доля заявок в срок", {}),
    ])

    # разность J2 (cnp - central) при неточном каталоге: отрицательная - выигрыш CNP
    f, ax = plt.subplots(figsize=(5.2, 3.4))
    xs = [r["param"] * 100 for r in speed["rows"]]
    m = [r["diff"]["J2_mean_flow"][0] for r in speed["rows"]]
    e = [r["diff"]["J2_mean_flow"][1] for r in speed["rows"]]
    ax.axhline(0, color="#555", lw=0.8)
    ax.errorbar(xs, m, yerr=e, capsize=3, lw=1.6, ms=5, color="#6A4C93", marker="D")
    ax.set_xlabel("Отклонение фактической скорости от паспортной, ±%")
    ax.set_ylabel("ΔJ2 = CNP − центр., мин")
    f.tight_layout()
    f.savefig(os.path.join(RES, "fig_speed.png"))
    plt.close(f)
    print("графики сохранены в", RES)


if __name__ == "__main__":
    main()
