"""Графики к работе № 4 по results/lab4.json (сначала запустить experiments_lab4.py)."""
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")

STYLE = {
    "central_unprot": dict(color="#6C757D", marker="o", ls="--", label="Централизованная (до защиты)"),
    "cnp_unprot":     dict(color="#D1495B", marker="s", ls="--", label="CNP (до защиты)"),
    "central_def":    dict(color="#2F6690", marker="o", ls="-",  label="Централизованная (с защитой)"),
    "cnp_def":        dict(color="#2A9D8F", marker="D", ls="-",  label="CNP (с защитой)"),
}

plt.rcParams.update({
    "font.family": "Arial", "font.size": 10,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.alpha": 0.3, "figure.dpi": 150,
})


def plot_series(ax, series, keys, metric, xscale=1.0):
    xs = [r["param"] * xscale for r in series["rows"]]
    for k in keys:
        m = [r[k][metric][0] for r in series["rows"]]
        e = [r[k][metric][1] for r in series["rows"]]
        ax.errorbar(xs, m, yerr=e, capsize=3, lw=1.7, ms=5.5, **STYLE[k])


def save_two_panel(name, series, keys, panels, xscale=1.0, legend_loc="best"):
    f, axes = plt.subplots(1, 2, figsize=(9.8, 3.7))
    for ax, (metric, xl, yl) in zip(axes, panels):
        plot_series(ax, series, keys, metric, xscale=xscale)
        ax.set_xlabel(xl)
        ax.set_ylabel(yl)
    axes[0].legend(frameon=False, fontsize=8.4, loc=legend_loc)
    f.tight_layout()
    path = os.path.join(RES, f"{name}.png")
    f.savefig(path)
    plt.close(f)
    return path


def main():
    with open(os.path.join(RES, "lab4.json"), encoding="utf-8") as fh:
        d = json.load(fh)

    # 1. Сводная диаграмма по сценариям D1–D8: нарушения И1–И4 и доля завершённых заявок до/после
    fx = d["fixed"]
    labels = ["D1\nЛожн.\nсообщ.", "D2\nПодм.\nцели", "D3\nПодм.\nполном.", "D4\nЗацикл.",
              "D5\nПротив.\nуказ.", "D6\nОтказ\nD и M", "D7\nВред.\nданные", "D8\nШторм\n(центр.)", "D8\nШторм\n(CNP)"]
    keys_fx = ["D1_false_msg", "D2_rogue_goal", "D3_authority", "D4_cyclic",
               "D5_conflict_cmd", "D6_outage", "D7_payload", "D8_combined_cent", "D8_combined_cnp"]
    xs = list(range(len(keys_fx)))
    w = 0.36
    f, axes = plt.subplots(1, 2, figsize=(10.2, 3.8))
    # Левая панель: доля успешно завершённых валидных заявок
    b_done = [fx[k]["before"]["valid_done_rate"] * 100 for k in keys_fx]
    a_done = [fx[k]["after"]["valid_done_rate"] * 100 for k in keys_fx]
    axes[0].bar([x - w / 2 for x in xs], b_done, width=w, color="#D1495B", alpha=0.85, label="До защиты")
    axes[0].bar([x + w / 2 for x in xs], a_done, width=w, color="#2A9D8F", alpha=0.90, label="После защиты")
    axes[0].set_xticks(xs)
    axes[0].set_xticklabels(labels, fontsize=7.6)
    axes[0].set_ylabel("Завершено валидных заявок, %")
    axes[0].set_ylim(0, 115)
    axes[0].legend(frameon=False, fontsize=8.5, loc="lower left")

    # Правая панель: утечка резерва (г) и нарушения (отмечены аннотацией)
    b_leak = [fx[k]["before"]["leaked_reserve"] for k in keys_fx]
    a_leak = [fx[k]["after"]["leaked_reserve"] for k in keys_fx]
    axes[1].bar([x - w / 2 for x in xs], b_leak, width=w, color="#D1495B", alpha=0.85, label="Утечка резерва до защиты")
    axes[1].bar([x + w / 2 for x in xs], a_leak, width=w, color="#2A9D8F", alpha=0.90, label="Утечка резерва после защиты")
    for x, k in zip(xs, keys_fx):
        v = fx[k]["before"]["J4_violations"]
        if v > 0:
            y = b_leak[x] + 12
            axes[1].text(x - w / 2, y, f"J4={v}", ha="center", va="bottom", fontsize=7.2, color="#8B1E2D", weight="bold")
    axes[1].set_xticks(xs)
    axes[1].set_xticklabels(labels, fontsize=7.6)
    axes[1].set_ylabel("Зависший (утекший) резерв, г")
    axes[1].set_ylim(0, max(b_leak) * 1.18 + 30)
    axes[1].legend(frameon=False, fontsize=8.5, loc="upper left")
    f.tight_layout()
    f.savefig(os.path.join(RES, "lab4_fig_scenarios.png"))
    plt.close(f)

    # 2. Византийские принтеры в CNP vs central (f = 0..3 из 6)
    f, axes = plt.subplots(1, 2, figsize=(9.8, 3.7))
    for ax, (metric, yl) in zip(axes, [
        ("valid_in_time", "Доля заявок в срок J1"),
        ("J2_mean_flow", "Среднее время обработки J2, мин"),
    ]):
        plot_series(ax, d["byzantine"], ["central_unprot", "cnp_unprot", "central_def", "cnp_def"], metric)
        ax.set_xticks([0, 1, 2, 3])
        ax.set_xlabel("Число скомпрометированных (лживых) принтеров f из 6")
        ax.set_ylabel(yl)
    axes[0].legend(frameon=False, fontsize=8.4, loc="lower left")
    f.tight_layout()
    f.savefig(os.path.join(RES, "lab4_fig_byzantine.png"))
    plt.close(f)

    # 3. Отказ диспетчера D разной длительности
    save_two_panel(
        "lab4_fig_crash", d["crash"],
        ["central_unprot", "cnp_unprot", "central_def", "cnp_def"],
        [
            ("valid_in_time", "Длительность отказа D без резервирования, мин", "Доля заявок в срок J1"),
            ("leaked_reserve", "Длительность отказа D без резервирования, мин", "Утечка резерва пластика, г"),
        ],
    )

    # 4. Комбинированный шторм сбоев и атак при потере сообщений 0..30 %
    save_two_panel(
        "lab4_fig_storm", d["storm"],
        ["central_unprot", "cnp_unprot", "central_def", "cnp_def"],
        [
            ("J4_violations", "Доля потерянных сообщений, %", "Число нарушений инвариантов J4"),
            ("valid_done_rate", "Доля потерянных сообщений, %", "Доля завершённых валидных заявок"),
        ],
        xscale=100.0,
    )
    print("графики работы № 4 сохранены в", os.path.relpath(RES, ROOT))


if __name__ == "__main__":
    main()
