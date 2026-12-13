"""Графики к работе № 3 по results/lab3.json (сначала запустить experiments_lab3.py)."""
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")

STYLE = {
    "fifo":               dict(color="#6C757D", marker="o", ls="--", label="FIFO (до введения механизма)"),
    "deadline":           dict(color="#E09F3E", marker="^", ls="-.", label="Приоритет по сроку (EDF)"),
    "arbiter_egal":       dict(color="#2F6690", marker="s", ls="-",  label="Арбитраж (эгалитарный)"),
    "arbiter_nash":       dict(color="#6A4C93", marker="D", ls=":",  label="Арбитраж Нэша"),
    "negotiation":        dict(color="#2A9D8F", marker="P", ls="-",  label="Переговоры + арбитраж + санкции"),
    "negotiation_nosanc": dict(color="#D1495B", marker="X", ls="--", label="Переговоры без санкций"),
    "central":            dict(color="#2F6690", marker="o", ls="-",  label="Централизованная (ЛР2)"),
    "cnp_seq":            dict(color="#D1495B", marker="s", ls="--", label="CNP последовательный (ЛР2)"),
    "cnp_par":            dict(color="#2A9D8F", marker="D", ls="-",  label="CNP параллельный + арбитраж (ЛР3)"),
}

plt.rcParams.update({
    "font.family": "Arial", "font.size": 10,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.alpha": 0.3, "figure.dpi": 150,
})


def plot_series(ax, series, regimes, metric, xscale=1.0):
    xs = [r["param"] * xscale for r in series["rows"]]
    for reg in regimes:
        m = [r[reg][metric][0] for r in series["rows"]]
        e = [r[reg][metric][1] for r in series["rows"]]
        ax.errorbar(xs, m, yerr=e, capsize=3, lw=1.7, ms=5.5, **STYLE[reg])


def save_two_panel(name, series, regimes, panels, xscale=1.0, legend_loc="best"):
    f, axes = plt.subplots(1, 2, figsize=(9.8, 3.7))
    for ax, (metric, xl, yl) in zip(axes, panels):
        plot_series(ax, series, regimes, metric, xscale=xscale)
        ax.set_xlabel(xl)
        ax.set_ylabel(yl)
    axes[0].legend(frameon=False, fontsize=8.4, loc=legend_loc)
    f.tight_layout()
    path = os.path.join(RES, f"{name}.png")
    f.savefig(path)
    plt.close(f)
    return path


def main():
    with open(os.path.join(RES, "lab3.json"), encoding="utf-8") as fh:
        d = json.load(fh)

    # 1. Глубина дефицита: J1 и эгалитарный критерий
    save_two_panel(
        "lab3_fig_scarcity", d["scarcity"],
        ["fifo", "deadline", "arbiter_egal", "arbiter_nash", "negotiation"],
        [
            ("J1_in_time", "Коэффициент обеспеченности материалом", "J1 — доля заявок в срок"),
            ("egalitarian", "Коэффициент обеспеченности материалом", "Эгалитарный критерий (min по классам)"),
        ],
    )

    # 2. Цена переговоров и справедливость по дефициту: индекс Джейна и J3
    save_two_panel(
        "lab3_fig_fairness_cost", d["scarcity"],
        ["fifo", "deadline", "arbiter_egal", "negotiation"],
        [
            ("jain_fairness", "Коэффициент обеспеченности материалом", "Индекс справедливости Джейна"),
            ("J3_msgs_per_done", "Коэффициент обеспеченности материалом", "J3 — сообщений на заявку"),
        ],
    )

    # 3. Дисбаланс потоков классов: эгалитарность и индекс справедливости Джейна
    save_two_panel(
        "lab3_fig_imbalance", d["imbalance"],
        ["fifo", "deadline", "arbiter_egal", "negotiation"],
        [
            ("egalitarian", "Доля заявок доминирующего класса (study), %", "Эгалитарный критерий (min по классам)"),
            ("jain_fairness", "Доля заявок доминирующего класса (study), %", "Индекс справедливости Джейна"),
        ],
        xscale=100.0,
    )

    # 4. Эгоистичный участник: без санкций vs с байесовскими санкциями
    save_two_panel(
        "lab3_fig_egoist", d["egoist"],
        ["fifo", "negotiation_nosanc", "negotiation"],
        [
            ("egalitarian", "Интенсивность потока λ, заявок/ч", "Эгалитарный критерий (min по классам)"),
            ("coop_in_time", "Интенсивность потока λ, заявок/ч", "Доля в срок у кооперативных классов"),
        ],
    )

    # 5. Параллельный CNP с арбитражем при росте задержки доставки
    save_two_panel(
        "lab3_fig_cnp_parallel", d["cnp_parallel"],
        ["central", "cnp_seq", "cnp_par"],
        [
            ("J1_in_time", "Задержка доставки δ, мин", "J1 — доля заявок в срок"),
            ("J2_mean_flow", "Задержка доставки δ, мин", "J2 — среднее время обработки, мин"),
        ],
    )
    print("графики работы № 3 сохранены в", os.path.relpath(RES, ROOT))


if __name__ == "__main__":
    main()
