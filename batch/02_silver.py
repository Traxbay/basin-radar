# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · Silver: typed, cleaned, entity-resolved
# MAGIC
# MAGIC | Table | Grain | What changes from bronze |
# MAGIC |---|---|---|
# MAGIC | `silver_operators` | one row per operator | ids as numbers, `aliases` as an array |
# MAGIC | `silver_wells` | one row per well | typed; operator id resolved to its canonical name |
# MAGIC | `silver_production` | one row per well and month | typed, de-duplicated, BOE added |
# MAGIC
# MAGIC **Units.** `oil_bbl` and `water_bbl` are barrels, `gas_mcf` is thousand cubic feet.
# MAGIC `boe` (barrels of oil equivalent) = `oil_bbl + gas_mcf / 6`, i.e. **1 boe = 6 Mcf** of gas.
# MAGIC
# MAGIC Rows whose API number does not match `NN-NNN-NNNNN-NN-NN` are dropped, as are production
# MAGIC rows without a valid month. `try_cast` turns an unparseable value into NULL instead of
# MAGIC failing the run (Databricks serverless uses ANSI SQL, where a bad `CAST` is an error).

# COMMAND ----------

API_PATTERN = r"^\d{2}-\d{3}-\d{5}-\d{2}-\d{2}$"
# passed as a bound query parameter: inside a SQL string literal the backslashes would be eaten

spark.sql("USE workspace.default")

# COMMAND ----------

# MAGIC %md ## silver_operators

# COMMAND ----------

spark.sql("""
    SELECT try_cast(id AS BIGINT)                       AS operator_id,
           trim(canonical_name)                         AS operator_name,
           try_cast(parent_id AS BIGINT)                AS parent_operator_id,
           from_json(aliases, 'array<string>')          AS aliases
    FROM bronze_operators
""").write.mode("overwrite").option("overwriteSchema", True).saveAsTable("silver_operators")

# COMMAND ----------

# MAGIC %md ## silver_wells
# MAGIC One row per API number, with the operator's canonical name joined in (gold needs names,
# MAGIC not ids).

# COMMAND ----------

spark.sql(
    """
    WITH typed AS (
        SELECT trim(w.api_number)                       AS api_number,
               w.state_code,
               w.county_code,
               w.well_name,
               try_cast(w.operator_id AS BIGINT)        AS operator_id,
               try_cast(w.spud_date AS DATE)            AS spud_date,
               w.status,
               w.field_name,
               w.formation,
               try_cast(w.total_depth_ft AS INT)        AS total_depth_ft,
               try_cast(w.tvd_ft AS INT)                AS tvd_ft,
               try_cast(w.latitude AS DECIMAL(8,5))     AS latitude,
               try_cast(w.longitude AS DECIMAL(8,5))    AS longitude,
               row_number() OVER (PARTITION BY trim(w.api_number)
                                  ORDER BY w._ingested_at DESC) AS rn
        FROM bronze_wells w
    )
    SELECT t.*, o.operator_name
    FROM typed t
    LEFT JOIN silver_operators o ON o.operator_id = t.operator_id
    WHERE t.rn = 1 AND t.api_number RLIKE :api_pattern
""",
    args={"api_pattern": API_PATTERN},
).drop("rn").write.mode("overwrite").option("overwriteSchema", True).saveAsTable("silver_wells")

# COMMAND ----------

# MAGIC %md ## silver_production
# MAGIC De-duplicated on `(api_number, production_month)`. If a month appears twice, the row with
# MAGIC the most `days_on` (then the most oil) is kept, so the result does not depend on file order.

# COMMAND ----------

spark.sql(
    """
    WITH typed AS (
        SELECT trim(api_number)                         AS api_number,
               trunc(try_cast(production_month AS DATE), 'MM') AS production_month,
               try_cast(oil_bbl   AS DECIMAL(14,2))     AS oil_bbl,
               try_cast(gas_mcf   AS DECIMAL(16,2))     AS gas_mcf,
               try_cast(water_bbl AS DECIMAL(14,2))     AS water_bbl,
               try_cast(days_on   AS INT)               AS days_on
        FROM bronze_production_monthly
    ),
    ranked AS (
        SELECT *, row_number() OVER (PARTITION BY api_number, production_month
                                     ORDER BY days_on DESC NULLS LAST,
                                              oil_bbl DESC NULLS LAST) AS rn
        FROM typed
        WHERE api_number RLIKE :api_pattern AND production_month IS NOT NULL
    )
    SELECT api_number, production_month, oil_bbl, gas_mcf, water_bbl, days_on,
           -- 1 boe = 6 Mcf of gas
           try_cast(coalesce(oil_bbl, 0) + coalesce(gas_mcf, 0) / 6 AS DECIMAL(16,2)) AS boe
    FROM ranked
    WHERE rn = 1
""",
    args={"api_pattern": API_PATTERN},
).write.mode("overwrite").option("overwriteSchema", True).saveAsTable("silver_production")

# COMMAND ----------

# MAGIC %md ## Checks
# MAGIC The notebook fails here if the silver contract is broken.

# COMMAND ----------

dupes = (
    spark.sql("""
    SELECT count(*) AS n FROM (
        SELECT api_number, production_month FROM silver_production
        GROUP BY 1, 2 HAVING count(*) > 1)
""")
    .first()
    .n
)
bad_api = (
    spark.sql(
        "SELECT count(*) AS n FROM silver_production WHERE api_number NOT RLIKE :api_pattern",
        args={"api_pattern": API_PATTERN},
    )
    .first()
    .n
)
no_operator = (
    spark.sql("SELECT count(*) AS n FROM silver_wells WHERE operator_name IS NULL").first().n
)
assert dupes == 0, f"{dupes} duplicate (api_number, production_month) keys"
assert bad_api == 0, f"{bad_api} malformed API numbers"
print(f"wells without a resolved operator: {no_operator}")
for t in ["silver_operators", "silver_wells", "silver_production"]:
    print(f"{t}: {spark.table(t).count()} rows")
