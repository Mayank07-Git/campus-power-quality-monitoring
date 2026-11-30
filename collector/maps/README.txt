Put the Janitza address list here, named exactly:  janitza-default_mappings.csv

It is the UMG 800 "DefaultList" (CSV, first line "version,1,..."), the same file the other team's
collector uses (their folder maps\janitza-default_mappings.csv on the lab PC). It is a Janitza file,
not their code. Without it, collector.py records only the core values (addresses 1000-1124).

check_map.py writes core_equivalents.csv and check_<meter>_<time>.csv into this folder.
