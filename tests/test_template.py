"""
Checks that template.yaml stays in step with the code:
  * the Glue table's columns match the Parquet schema history.py writes
  * the saved Athena queries match the files in sql/
"""
import sys
from pathlib import Path

import pyarrow as pa
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import history  # noqa: E402

GLUE_TYPES = {pa.date32(): "date", pa.string(): "string", pa.float64(): "double", pa.bool_(): "boolean"}


class CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation's short tags (!Sub, !Ref ...) as plain values."""


CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: (
    loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
    else loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode)
    else loader.construct_mapping(node)))


def _template():
    return yaml.load((ROOT / "template.yaml").read_text(encoding="utf-8"), Loader=CfnLoader)


def test_glue_columns_match_the_parquet_schema():
    cols = _template()["Resources"]["HistoryTable"]["Properties"]["TableInput"]["StorageDescriptor"]["Columns"]
    assert [(c["Name"], c["Type"]) for c in cols] == [(f.name, GLUE_TYPES[f.type]) for f in history.SCHEMA]


def _norm(sql):
    return "\n".join(line.rstrip() for line in sql.strip().splitlines())


def test_saved_queries_match_the_sql_files():
    res = _template()["Resources"]
    pairs = {"CreateViewQuery": "03_create_daily_signals_view", "HySpreadWarningQuery": "q1_hy_spread_warning_dates",
             "CccEpisodesQuery": "q2_ccc_episodes", "MonthlyMixQuery": "q3_monthly_status_mix"}
    for resource, name in pairs.items():
        in_template = res[resource]["Properties"]["QueryString"].replace("${GlueDatabase}.", "credit_monitor.")
        assert _norm(in_template) == _norm((ROOT / "sql" / f"{name}.sql").read_text(encoding="utf-8")), resource
