import argparse
import json
from hashlib import sha256
from pathlib import Path

BENCHMARK_SOURCE = Path("docs/verification-benchmark.json")


def summarize(source):
    raw = source.read_bytes()
    report = json.loads(raw)
    sql = report["sql_mutations"]
    return {
        "source": BENCHMARK_SOURCE.as_posix(),
        "source_sha256": sha256(raw).hexdigest(),
        "checked_at": report["checked_at"],
        "model_mode": report["model_mode"],
        "live_model_validation": report["live_model_validation"],
        "per_tier": report["per_tier"],
        "reference_questions": sql["reference_questions"],
        "valid_faulty_cases": sql["valid_faulty_cases"],
        "equivalent_mutations_excluded_from_rates": sql["equivalent_mutations_excluded_from_rates"],
        "metrics": sql["metrics"],
        "metrics_with_equivalent_controls": sql["metrics_with_equivalent_controls"],
        "per_mutation_type": sql["per_mutation_type"],
    }


def main():
    parser = argparse.ArgumentParser(description="Refresh the bundled benchmark display snapshot")
    parser.add_argument("--source", type=Path, default=BENCHMARK_SOURCE)
    args = parser.parse_args()
    Path(__file__).with_name("benchmark-summary.json").write_text(
        json.dumps(summarize(args.source), indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
