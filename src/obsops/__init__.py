"""obsops: project harness for satellite observation data analysis.

Analysis scripts use the functions re-exported here::

    import obsops

    emin = obsops.param("emin", 60.0, unit="eV")
    fits = obsops.data("fits")
    table.to_csv(obsops.out("summary.csv"))
    obsops.result("slope", 0.31, unit="nT/eV")
"""

from obsops.api import data, out, param, result, run_id, scope, store_output
from obsops.providers import DataRef

__all__ = [
    "DataRef",
    "data",
    "out",
    "param",
    "result",
    "run_id",
    "scope",
    "store_output",
]

__version__ = "0.1.0.dev0"
