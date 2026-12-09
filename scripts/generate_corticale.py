# /// script
# requires-python = ">=3.12"
# dependencies = ["probeinterface", "matplotlib"]
# ///
"""Generator for the Corticale SiNAPS probe library.

Builds one probeinterface JSON per probe model, plus a preview PNG with the
Corticale logo, and writes them to corticale/<model>/. The PNG follows
generate_image.py, with a tip zoom on single-shank probes. Every dimension
comes from the Corticale
technical datasheet and is stored in Corticale/sinaps_probe_maps in two levels:

- ``Arrangement`` describes a single shank. There is one for each electrode
  layout (2 or 4 columns): electrode size, horizontal and vertical pitch,
  where the columns sit across the shank width, and the shape of the tip.

- ``Model`` describes a probe (M0001 ... M0005). It picks an arrangement and
  adds what differs between probes: number of shanks, electrodes per shank,
  shank length and, for multi-shank probes, the distance between shanks.

Coordinates are in micrometres, with the probe seen from the front and the
tip pointing down. The origin is the centre of electrode 0 (bottom-left);
x grows to the right, y grows up the shank. An integrated reference strip
runs along the right edge of each shank, which is why the electrode columns
are not centred in the shank.

Electrodes are numbered shank by shank from the left, then row by row from
the tip up, then column by column from the left, starting at 0:

    id = shank * pixels_per_shank + row * columns + column

Besides model name and manufacturer, each JSON stores the tip of every shank
and the shank thickness, which a 2D layout cannot show. The IMEC probes in 
this library do the same.

Run with: uv run scripts/generate_corticale.py <sinaps_probe_maps folder> [--output-folder DIR]
"""

import csv
import math
from argparse import ArgumentParser
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from probeinterface import Probe, ProbeGroup, write_probeinterface
from probeinterface.plotting import plot_probe

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "apps" / "probe-viewer" / "public" / "logos" / "corticale.png"
MANUFACTURER = "corticale"
BASE_BAND_UM = 50.0  # height of the band joining the shanks at the top (multi-shank, drawing only)


@dataclass(frozen=True)
class Arrangement:
    """Electrode-array arrangement: the geometry of a single shank.

    All lengths in micrometres, with the symbols used on the datasheet.
    """

    columns: int  # electrode columns per shank
    Ew: float  # electrode side (square electrodes, Eh x Ew)
    Hp: float  # horizontal pitch between columns, centre to centre
    Vp: float  # vertical pitch between rows, centre to centre
    Rw: float  # width of the integrated reference strip along the right shank edge
    Rgw: float  # lateral gap between the last column and the reference strip
    Rgh: float  # gap between the end of the tapered tip and the lower edge of the first electrode
    d_tip: float  # distance from the tip to the lower edge of the first electrode
    W2: float  # shank width, the same for every model with this arrangement

    # -- Derived geometry, in the electrode-0 frame -------------------------

    @property
    def m_sx(self) -> float:
        """Left margin: left shank edge to left edge of the first column."""
        return self.W2 - self.Rw - self.Rgw - (self.columns - 1) * self.Hp - self.Ew

    @property
    def shank_left_x(self) -> float:
        """x of the left shank edge."""
        return -(self.m_sx + self.Ew / 2)

    @property
    def shank_right_x(self) -> float:
        """x of the right shank edge."""
        return self.shank_left_x + self.W2

    @property
    def reference_strip_x(self) -> tuple[float, float]:
        """x range of the integrated reference strip (not part of the contour)."""
        start = (self.columns - 1) * self.Hp + self.Ew / 2 + self.Rgw
        return (start, self.shank_right_x)

    @property
    def shoulder_y(self) -> float:
        """y where the shank stops tapering towards the tip."""
        return -(self.Rgh + self.Ew / 2)

    @property
    def tip(self) -> tuple[float, float]:
        """Tip of the shank: centred laterally on the shank."""
        return (self.shank_left_x + self.W2 / 2, -(self.d_tip + self.Ew / 2))

    @property
    def tip_angle_deg(self) -> float:
        """Full tip angle implied by the dimensions above (informative only)."""
        taper_length = self.shoulder_y - self.tip[1]
        return math.degrees(2 * math.atan((self.W2 / 2) / taper_length))


@dataclass(frozen=True)
class Model:
    """One SiNAPS probe model.

    All lengths in micrometres.
    """

    code: str  # model name, also the folder and file name
    spec: Arrangement  # geometry of each shank
    shanks: int  # number of shanks
    pixels_per_shank: int  # electrodes on each shank
    L2: float  # shank length, measured from the tip
    thickness: float  # shank (and base) thickness
    W3: float | None = None  # shank pitch, centre to centre (multi-shank only)

    @property
    def rows(self) -> int:
        """Electrode rows per shank."""
        rows, remainder = divmod(self.pixels_per_shank, self.spec.columns)
        assert remainder == 0, f"{self.code}: pixels per shank not a multiple of the columns"
        return rows

    def shank_offset(self, shank: int) -> float:
        """x shift of a shank with respect to shank 0."""
        return float(shank * self.W3) if self.shanks > 1 else 0.0


def load_models(data_folder: Path) -> list[Model]:
    """Probe models from arrangements.csv and models.csv."""
    arrangements = {}
    with open(data_folder / "arrangements.csv", newline="") as f:
        for row in csv.DictReader(f):
            arrangements[row["arrangement"]] = Arrangement(
                columns=int(row["columns"]),
                Ew=float(row["Ew"]),
                Hp=float(row["Hp"]),
                Vp=float(row["Vp"]),
                Rw=float(row["Rw"]),
                Rgw=float(row["Rgw"]),
                Rgh=float(row["Rgh"]),
                d_tip=float(row["d_tip"]),
                W2=float(row["W2"]),
            )
    with open(data_folder / "models.csv", newline="") as f:
        return [
            Model(
                code=row["model"],
                spec=arrangements[row["arrangement"]],
                shanks=int(row["shanks"]),
                pixels_per_shank=int(row["pixels_per_shank"]),
                L2=float(row["L2"]),
                thickness=float(row["thickness"]),
                W3=float(row["W3"]) if row["W3"] else None,
            )
            for row in csv.DictReader(f)
        ]


def contact_positions(model: Model) -> list[list[float]]:
    """Electrode centres, in id order (shank, then row, then column).

    Rounded to 0.01 um to drop floating-point noise (e.g. 3 * 30.33).
    """
    spec = model.spec
    return [
        [round(model.shank_offset(shank) + column * spec.Hp, 2), round(row * spec.Vp, 2)]
        for shank in range(model.shanks)
        for row in range(model.rows)
        for column in range(spec.columns)
    ]


def shank_tips(model: Model) -> list[list[float]]:
    """Tip of every shank, left to right."""
    tip_x, tip_y = model.spec.tip
    return [[model.shank_offset(shank) + tip_x, tip_y] for shank in range(model.shanks)]


def planar_contour(model: Model) -> list[list[float]]:
    """Outline of the shanks, from the tips up to the base.

    Five points per shank (top-left, left shoulder, tip, right shoulder,
    top-right). Shanks are chained left to right at the top, where they join
    the base. On multi-shank probes the two outer corners are raised by
    BASE_BAND_UM, so the shanks hang from a visible band, as in the
    sinaps-research-platform entries.
    """
    spec = model.spec
    tip_x, tip_y = spec.tip
    top_y = tip_y + model.L2
    contour = []
    for shank in range(model.shanks):
        dx = model.shank_offset(shank)
        contour += [
            [dx + spec.shank_left_x, top_y],
            [dx + spec.shank_left_x, spec.shoulder_y],
            [dx + tip_x, tip_y],
            [dx + spec.shank_right_x, spec.shoulder_y],
            [dx + spec.shank_right_x, top_y],
        ]
    if model.shanks > 1:
        contour[0][1] += BASE_BAND_UM
        contour[-1][1] += BASE_BAND_UM
    return contour


def description(model: Model) -> str:
    shanks = "1 shank" if model.shanks == 1 else f"{model.shanks} shanks"
    return (
        f"SiNAPS Generation II, {model.shanks * model.pixels_per_shank} electrodes, "
        f"{shanks}, {model.spec.columns} columns"
    )


def build_probe(model: Model) -> Probe:
    spec = model.spec
    probe = Probe(ndim=2, si_units="um")
    probe.set_contacts(
        positions=contact_positions(model),
        shapes="square",
        shape_params={"width": spec.Ew},
        shank_ids=[str(i // model.pixels_per_shank) for i in range(model.shanks * model.pixels_per_shank)]
        if model.shanks > 1
        else None,
    )
    probe.set_contact_ids([str(i) for i in range(probe.get_contact_count())])
    probe.set_planar_contour(planar_contour(model))
    probe.annotate(
        model_name=model.code,
        manufacturer=MANUFACTURER,
        first_index=0,
        description=description(model),
        shank_tips=shank_tips(model),
        shank_thickness_um=model.thickness,
    )
    return probe


def save_preview(probe: Probe, model: Model, out_file: Path) -> None:
    """Preview PNG, laid out as generate_image.py (-ids, plus -z on
    single-shank probes), with the Corticale logo in the top-right corner."""
    zoom = model.shanks == 1
    fig, axs = plt.subplots(figsize=(15, 15), ncols=2 if zoom else 1)
    ax_full, ax_tip = axs if zoom else (axs, None)
    title = (
        f"{MANUFACTURER} - {model.code}\n{probe.description}\n"
        f"{probe.get_contact_count()}ch {probe.get_shank_count()}shank(s)"
    )
    for ax in (ax_full, ax_tip):
        if ax is None:
            continue
        plot_probe(probe, with_contact_id=True, ax=ax)
        for txt in ax.texts:
            txt.set_fontsize(2)
        ax.set_title("")
        ax.tick_params(axis="both", which="major", labelsize=10)
    ax_full.set_ylabel("Y (µm)", fontsize=10)
    if zoom:
        contour = probe.probe_planar_contour
        left, right = contour[:, 0].min(), contour[:, 0].max()
        width = right - left
        ax_tip.set_xlim(left - 0.5 * width, right + 0.5 * width)
        ax_tip.set_ylim(contour[:, 1].min() - 20, 200)
        for ax in (ax_full, ax_tip):
            ax.spines[["top", "right"]].set_visible(False)
        ax_full.set_xlabel("")
        fig.suptitle(title, fontsize=15)
    else:
        ax_full.set_title(title, fontsize=15)
        ax_full.set_xlabel("X (µm)", fontsize=10)

    logo_ax = fig.add_axes([0.78, 0.88, 0.17, 0.06])  # top-right corner
    logo_ax.imshow(plt.imread(LOGO))
    logo_ax.axis("off")

    fig.savefig(out_file, dpi=600)
    plt.close(fig)


def main() -> None:
    parser = ArgumentParser()
    parser.add_argument("data_folder", type=Path)
    parser.add_argument("--output-folder", type=Path, default=ROOT / MANUFACTURER)
    args = parser.parse_args()
    for model in load_models(args.data_folder):
        probe = build_probe(model)
        group = ProbeGroup()
        group.add_probe(probe)

        out_dir = args.output_folder / model.code
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{model.code}.json"
        write_probeinterface(out_file, group)
        save_preview(probe, model, out_file.with_suffix(".png"))
        print(f"wrote {out_file} and .png  ({description(model)})")


if __name__ == "__main__":
    main()
