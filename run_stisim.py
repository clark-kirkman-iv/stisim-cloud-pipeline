from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import sciris as sc
import starsim as ss
import stisim as sti

PARAMETERS_FILENAME = "parameters.json"

def make_interventions():
    """Create HIV testing interventions and PrEP."""
    scaleup_years = np.arange(1990, 2021)
    years = np.arange(1990, 2041)
    n_scaleup = len(scaleup_years)
    n_future = len(years) - n_scaleup

    fsw_prob = np.concatenate([np.linspace(0, 0.75, n_scaleup), np.linspace(0.75, 0.85, n_future)])
    gp_prob = np.concatenate([np.linspace(0, 0.5, n_scaleup), np.linspace(0.5, 0.6, n_future)])
    low_cd4_prob = np.concatenate([np.linspace(0, 0.85, n_scaleup), np.linspace(0.85, 0.95, n_future)])

    def fsw_eligibility(sim):
        return sim.networks.structuredsexual.fsw & ~sim.diseases.hiv.diagnosed & ~sim.diseases.hiv.on_art

    def other_eligibility(sim):
        return ~sim.networks.structuredsexual.fsw & ~sim.diseases.hiv.diagnosed & ~sim.diseases.hiv.on_art

    def low_cd4_eligibility(sim):
        return (sim.diseases.hiv.cd4 < 200) & ~sim.diseases.hiv.diagnosed

    fsw_testing = sti.HIVTest(years=years, test_prob_data=fsw_prob, name="fsw_testing", eligibility=fsw_eligibility)
    other_testing = sti.HIVTest(years=years, test_prob_data=gp_prob, name="other_testing", eligibility=other_eligibility)
    low_cd4_testing = sti.HIVTest(years=years, test_prob_data=low_cd4_prob, name="low_cd4_testing",
                                  eligibility=low_cd4_eligibility)
    prep = sti.Prep()

    return [fsw_testing, other_testing, low_cd4_testing, prep]

def build_sim(input_dir: Path) -> sti.Sim:
    """Build a STIsim simulation purely from staged input files in input_dir."""
    params_path = Path(input_dir, PARAMETERS_FILENAME)
    if not params_path.is_file():
        raise FileNotFoundError(f"Missing resolved parameters file: {params_path}")

    all_parameters = json.loads(params_path.read_text(encoding="utf-8"))
    data_dir = Path(input_dir, "input") if Path(input_dir, "input").is_dir() else input_dir

    routed = sti.route_pars(pars=all_parameters)
    nw_pars = dict(routed.nw)
    hiv_pars = dict(routed.sti)
    for k in (*routed.nw, *routed.sti):
        all_parameters.pop(k)

    init_prev = pd.read_csv(Path(data_dir, "init_prev_hiv.csv"))
    condom_data = pd.read_csv(Path(data_dir, "condom_use.csv"))
    art_data = pd.read_csv(Path(data_dir, "art_coverage.csv")).set_index(keys="year")
    vmmc_data = pd.read_csv(Path(data_dir, "vmmc_coverage.csv")).set_index(keys="year")
    hiv_data = pd.read_csv(Path(data_dir, "zimbabwe_hiv_data.csv"))

    hiv = sti.HIV(init_prev_data=init_prev, **hiv_pars)
    network = sti.StructuredSexual(condom_data=condom_data, **nw_pars)
    art = sti.ART(coverage=art_data)
    vmmc = sti.VMMC(coverage=vmmc_data)

    intvs = make_interventions() + [art, vmmc]
    user_intvs = sc.tolist(all_parameters.pop("interventions", []))

    return sti.Sim(demographics="zimbabwe", datafolder=data_dir, diseases=[hiv],
                   networks=[network, ss.MaternalNet(), ss.BreastfeedingNet()],
                   interventions=intvs + user_intvs, data=hiv_data, **all_parameters)

def run_sim(sim: sti.Sim, output_dir: Path, verbose: bool = False) -> None:
    """Execute a compiled STIsim simulation and write results to output_dir."""
    sim.run()

    if verbose:
        print(f"Writing results to {output_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    prevalence = sim.results.hiv.prevalence[:]
    output_file = Path(output_dir, "prevalence.csv")
    pd.DataFrame(prevalence).to_csv(output_file)

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Execute a single STIsim simulation from staged input files.")
    parser.add_argument("-i", "--input-dir", type=Path, default=Path("inputs"),
                        help="Directory containing staged simulation input files (Default: inputs).")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("outputs"),
                        help="Directory where simulation outputs are written (Default: outputs).")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Enable verbose progress logging.")
    return parser.parse_args(argv)

def main(args: argparse.Namespace) -> None:
    sim = build_sim(input_dir=args.input_dir)
    run_sim(sim=sim, output_dir=args.output_dir, verbose=args.verbose)

if __name__ == "__main__":
    args = parse_args()
    main(args=args)
