# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · Gold: tables the dashboard reads
# MAGIC
# MAGIC | Table | Grain | Answers |
# MAGIC |---|---|---|
# MAGIC | `gold_basin_activity` | one row per month | How busy was the basin? |
# MAGIC | `gold_well_trends` | one row per well and month | Is each well rising or declining? |
# MAGIC | `gold_operator_league` | one row per operator | Who has produced the most oil? |
# MAGIC
# MAGIC A well is **active** in a month when `days_on > 0`. Volumes stay in barrels / Mcf;
# MAGIC `boe` uses 1 boe = 6 Mcf (see silver).

# COMMAND ----------

spark.sql("USE workspace.default")

# COMMAND ----------

# MAGIC %md ## gold_basin_activity

# COMMAND ----------

spark.sql("""
    SELECT production_month,
           count(DISTINCT CASE WHEN days_on > 0 THEN api_number END) AS active_wells,
           sum(oil_bbl)                                               AS total_oil_bbl,
           sum(gas_mcf)                                               AS total_gas_mcf,
           sum(boe)                                                   AS total_boe,
           CAST(avg(CASE WHEN days_on > 0 THEN days_on END) AS DECIMAL(5,2))
                                                                      AS avg_days_on
    FROM silver_production
    GROUP BY production_month
""").write.mode("overwrite").option("overwriteSchema", True).saveAsTable("gold_basin_activity")

# COMMAND ----------

# MAGIC %md ## gold_well_trends
# MAGIC Month-over-month oil change from `lag()`. The change is only computed when the previous
# MAGIC row is the calendar month just before and had oil (no divide by zero, no jumping a gap).
# MAGIC More than +5 % is `rising`, less than −5 % is `declining`, anything in between is `stable`.

# COMMAND ----------

spark.sql("""
    WITH lagged AS (
        SELECT api_number, production_month, oil_bbl,
               lag(oil_bbl)          OVER w AS prev_oil_bbl,
               lag(production_month) OVER w AS prev_month
        FROM silver_production
        WINDOW w AS (PARTITION BY api_number ORDER BY production_month)
    ),
    changed AS (
        SELECT api_number, production_month, oil_bbl, prev_oil_bbl,
               -- nullif: a month after zero oil has no % change (and ANSI SQL forbids x / 0)
               (oil_bbl - prev_oil_bbl) / nullif(prev_oil_bbl, 0) AS ratio
        FROM lagged
        WHERE prev_month IS NULL OR prev_month = add_months(production_month, -1)
        UNION ALL
        -- after a gap in reporting there is no previous month to compare with
        SELECT api_number, production_month, oil_bbl, NULL, NULL
        FROM lagged
        WHERE prev_month < add_months(production_month, -1)
    )
    SELECT api_number, production_month, oil_bbl, prev_oil_bbl,
           CAST(round(ratio * 100, 2) AS DECIMAL(10,2)) AS oil_mom_change_pct,
           CASE WHEN ratio >  0.05 THEN 'rising'
                WHEN ratio < -0.05 THEN 'declining'
                WHEN ratio IS NOT NULL THEN 'stable'
           END AS trend
    FROM changed
""").write.mode("overwrite").option("overwriteSchema", True).saveAsTable("gold_well_trends")

# COMMAND ----------

# MAGIC %md ## gold_operator_league
# MAGIC Operator names come from `silver_wells` (canonical names), not ids. `well_count` counts
# MAGIC every well the operator holds, including ones with no production yet.

# COMMAND ----------

spark.sql("""
    SELECT coalesce(w.operator_name, 'Unknown operator')   AS operator_name,
           count(DISTINCT w.api_number)                     AS well_count,
           coalesce(sum(p.oil_bbl), 0)                      AS cumulative_oil_bbl,
           coalesce(sum(p.boe), 0)                          AS cumulative_boe,
           dense_rank() OVER (ORDER BY coalesce(sum(p.oil_bbl), 0) DESC) AS oil_rank
    FROM silver_wells w
    LEFT JOIN silver_production p USING (api_number)
    GROUP BY 1
""").write.mode("overwrite").option("overwriteSchema", True).saveAsTable("gold_operator_league")

# COMMAND ----------

display(spark.table("gold_operator_league").orderBy("oil_rank"))
