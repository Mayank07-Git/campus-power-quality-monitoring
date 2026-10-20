# Campus Power Quality Monitoring with Load Identification (TH Köln)

This repository hosts the software pipeline for monitoring campus Janitza energy meters via Modbus TCP. 

### Key Modules:
- **Data Acquisition & Logging:** High-frequency polling (~200 ms / 1 s) with UTC timestamps and data quality flags.
- **Power Quality Analysis:** EN 50160 evaluation against IEC 61000-4-30 standard aggregation windows (10 s, 10 min, 2 h).
- **Anomaly Detection:** Seasonal robust z-score (median/MAD) and LightGBM expected-value residual models.
- **Non-Intrusive Load Monitoring (NILM):** Event detection, feature extraction (dP, dQ, harmonics), Random Forest / LightGBM load classification, and power estimation.
