# Databricks notebook source
# MAGIC %md
# MAGIC # 01 · Bronze: raw CSVs as Delta tables
# MAGIC
# MAGIC Loads the CSVs written by `python -m batch.export_tables` (uploaded to the volume below)
# MAGIC into `bronze_<table>` Delta tables, exactly as exported: every column is a string, nothing
# MAGIC is cleaned. Two lineage columns are added: `_source_file` and `_ingested_at`.
# MAGIC Re-running replaces the tables, so the notebook is safe to run again.

# COMMAND ----------

RAW = "/Volumes/workspace/default/radar/raw"
TABLES = [
    "operators",
    "wells",
    "permits",
    "production_monthly",
    "eia_crude_production_monthly",
]

spark.sql("USE workspace.default")

# COMMAND ----------

from pyspark.sql import functions as F

for table in TABLES:
    df = (
        spark.read.option("header", True)
        .option("inferSchema", False)  # bronze keeps raw strings; silver assigns types
        .option("escape", '"')  # the export doubles quotes inside quoted fields
        .csv(f"{RAW}/{table}.csv")
        .select("*", F.col("_metadata.file_path").alias("_source_file"))
        .withColumn("_ingested_at", F.current_timestamp())
    )
    df.write.mode("overwrite").option("overwriteSchema", True).saveAsTable(f"bronze_{table}")
    print(f"bronze_{table}: {spark.table(f'bronze_{table}').count()} rows")
