"""tenant_gen — a seeded, realistic synthetic Domo tenant for demos.

`generate_tenant(seed=7)` builds a fictional manufacturer ("Northwind
Manufacturing") with ~40 pages, ~150 cards, ~80 DataFlows (~70 Magic ETL, ~10
SQL), ~200 DataSets and ~25 source systems, plus 90 days of usage and run
history. It returns EXACTLY the snapshot shape `core.snapshot.capture` saves,
so the console, the MCP server and Genie Code treat it like a real customer.

Design notes
------------
* Deterministic: one `random.Random(seed)` drives every choice and timestamps
  are relative to `as_of` (default: today 00:00 UTC), so the same seed on the
  same day yields an identical tenant.
* Every DataFlow carries a full triplet built to go through the real
  transpiler: Magic ETL DAGs only use the action types the ParseAgent supports
  (LoadFromVault, Filter, AddFormula, GroupBy, MergeJoin, SelectValues,
  PublishToVault) and always end in a SelectValues that produces the exact
  output schema, so the schema-parity gate holds. Beast Modes only use the
  verified function set (SUM, COUNT, AVG, MIN, MAX, NULLIF, CASE); date math
  is done in the ETL (DATEDIFF / DATE_TRUNC in AddFormula) and Beast Modes
  aggregate the derived columns. SQL DataFlows carry a SQL body and land as
  NEEDS_REVIEW, as in production.
* Lineage is multi-level: source → conformed → summary / blend → executive
  scorecard → card, with shared datasets, copy-of-copy duplicates, dormant
  pages, orphan cards, shadow-IT spreadsheet flows and writeback forms.
* Cards carry an `_beastModes` enrichment (the instance-API card export) so
  project / intake tooling can see every card's calculated fields, not just
  the primary card in each triplet.
"""

from __future__ import annotations

import datetime
import random
import re
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

Col = Tuple[str, str]   # (name, Domo type)

REGIONS = ["North America", "Europe", "Asia Pacific", "Latin America"]
NUMERIC = ("LONG", "DECIMAL", "DOUBLE")

# --------------------------------------------------------------------------- #
# Domain catalogue — the fictional company's business areas and source tables
# --------------------------------------------------------------------------- #
# Entity tuple:
#   (dataset name, source system, id col, date col, (status col, [values], drop),
#    [measure cols], [extra cols], (rows lo, rows hi), role)
# role: "conform" = gets a conform flow; "shadow" = spreadsheet/manual conform
#       flow (citizen-dev); "raw" = used directly by cards or not at all.
DOMAINS: List[Dict[str, Any]] = [
    {
        "key": "aftersales", "label": "Aftersales", "team": "Aftersales Ops Analytics",
        "dims": [("region", "STRING"), ("product_line", "STRING"), ("dealer_id", "STRING")],
        "join_key": "product_line",
        "pages": ["Aftersales Executive", "Warranty Operations", "Service Performance",
                  "Parts & Dealer Network"],
        "entities": [
            ("Warranty_Claims_EBS", "Oracle EBS", "claim_id", "claim_date",
             ("claim_status", ["OPEN", "APPROVED", "PAID", "REJECTED"], "REJECTED"),
             [("claim_amount", "DECIMAL"), ("labor_hours", "DOUBLE"), ("parts_cost", "DECIMAL")],
             [("failure_code", "STRING")], (2_400_000, 6_800_000), "conform"),
            ("Service_Tickets_SNOW", "ServiceNow", "ticket_id", "opened_date",
             ("ticket_state", ["NEW", "IN_PROGRESS", "RESOLVED", "CLOSED"], None),
             [("resolution_hours", "DOUBLE"), ("reopen_count", "LONG")],
             [("priority", "STRING")], (900_000, 2_100_000), "conform"),
            ("Service_Parts_Orders_S4", "SAP S/4HANA", "order_id", "order_date",
             ("order_status", ["OPEN", "SHIPPED", "BACKORDER", "CANCELLED"], "CANCELLED"),
             [("order_qty", "LONG"), ("filled_qty", "LONG"), ("order_value", "DECIMAL")],
             [("part_number", "STRING")], (5_000_000, 11_000_000), "conform"),
            ("Dealer_Field_Visits", "Oracle Field Service", "visit_id", "visit_date",
             ("visit_status", ["SCHEDULED", "COMPLETED", "MISSED"], "MISSED"),
             [("visit_hours", "DOUBLE"), ("parts_used", "LONG")],
             [("technician_id", "STRING")], (180_000, 420_000), "conform"),
            ("Warranty_Reserve_Adjustments_XLS", "Excel/Workbench", "adjustment_id", "adjustment_date",
             ("adjustment_type", ["ACCRUAL", "RELEASE", "TRUE_UP"], None),
             [("reserve_amount", "DECIMAL")], [("analyst_note", "STRING")], (800, 4_000), "shadow"),
            ("Recall_Campaign_Tracker", "Google Sheets", "campaign_id", "launch_date",
             ("campaign_status", ["PLANNED", "ACTIVE", "CLOSED"], None),
             [("affected_units", "LONG"), ("remedied_units", "LONG")], [], (40, 300), "raw"),
            ("Telematics_Fault_Events", "Azure Blob (IoT)", "event_id", "event_date",
             ("severity", ["LOW", "MEDIUM", "HIGH", "CRITICAL"], None),
             [("fault_count", "LONG"), ("odometer_km", "DOUBLE")], [("dtc_code", "STRING")],
             (18_000_000, 40_000_000), "raw"),
            ("Dealer_Master_SFDC", "Salesforce", "account_id", "onboarded_date",
             ("account_status", ["ACTIVE", "INACTIVE"], None),
             [("dealer_tier_score", "DOUBLE")], [("dealer_name", "STRING")], (1_800, 3_200), "raw"),
        ],
    },
    {
        "key": "customer", "label": "Customer & Sales", "team": "Commercial Analytics",
        "dims": [("region", "STRING"), ("account_id", "STRING"), ("customer_segment", "STRING")],
        "join_key": "account_id",
        "pages": ["Customer 360 Overview", "Order Backlog & Bookings", "Accounts Receivable",
                  "Customer Returns"],
        "entities": [
            ("Customer_Orders_EBS", "Oracle EBS", "order_id", "order_date",
             ("order_status", ["BOOKED", "SHIPPED", "INVOICED", "CANCELLED"], "CANCELLED"),
             [("order_amount", "DECIMAL"), ("order_lines", "LONG"), ("discount_amount", "DECIMAL")],
             [("sales_rep", "STRING")], (3_000_000, 7_500_000), "conform"),
            ("Customer_Opportunities_SFDC", "Salesforce", "opportunity_id", "close_date",
             ("stage", ["PROSPECT", "QUOTE", "NEGOTIATION", "WON", "LOST"], None),
             [("pipeline_amount", "DECIMAL"), ("win_probability", "DOUBLE")],
             [("opportunity_owner", "STRING")], (120_000, 380_000), "conform"),
            ("Customer_Invoices_NetSuite", "NetSuite", "invoice_id", "invoice_date",
             ("invoice_status", ["OPEN", "PAID", "OVERDUE", "VOID"], "VOID"),
             [("invoice_amount", "DECIMAL"), ("days_to_pay", "LONG")], [], (1_500_000, 3_400_000), "conform"),
            ("Customer_Returns_RMA", "SQL Server (WMS)", "rma_id", "rma_date",
             ("rma_status", ["REQUESTED", "RECEIVED", "CREDITED", "DENIED"], "DENIED"),
             [("return_qty", "LONG"), ("credit_amount", "DECIMAL")],
             [("return_reason", "STRING")], (90_000, 260_000), "conform"),
            ("Key_Account_Targets_XLS", "Excel/Workbench", "target_id", "target_date",
             ("plan_type", ["BUDGET", "FORECAST"], None),
             [("target_amount", "DECIMAL")], [], (300, 1_200), "shadow"),
            ("Customer_Master_SFDC", "Salesforce", "customer_id", "created_date",
             ("customer_status", ["ACTIVE", "PROSPECT", "CHURNED"], None),
             [("lifetime_value", "DECIMAL")], [("customer_name", "STRING")], (22_000, 48_000), "raw"),
            ("Customer_Price_List_S4", "SAP S/4HANA", "price_id", "effective_date",
             ("price_status", ["CURRENT", "FUTURE", "EXPIRED"], None),
             [("list_price", "DECIMAL")], [("sku", "STRING")], (60_000, 140_000), "raw"),
            ("Customer_NPS_Survey", "Qualtrics", "response_id", "response_date",
             ("survey_wave", ["Q1", "Q2", "Q3", "Q4"], None),
             [("nps_score", "LONG")], [("verbatim", "STRING")], (8_000, 30_000), "raw"),
        ],
    },
    {
        "key": "manufacturing", "label": "Plant Operations", "team": "Plant Systems Team",
        "dims": [("region", "STRING"), ("plant_id", "STRING"), ("line_id", "STRING")],
        "join_key": "plant_id",
        "pages": ["Plant Operations", "OEE & Downtime", "Production Scheduling",
                  "Energy & Utilities"],
        "entities": [
            ("Production_Orders_MES", "SQL Server (MES)", "production_order_id", "start_date",
             ("order_status", ["RELEASED", "RUNNING", "COMPLETE", "SCRAPPED"], None),
             [("planned_qty", "LONG"), ("good_qty", "LONG"), ("scrap_qty", "LONG")],
             [("part_number", "STRING")], (1_200_000, 3_000_000), "conform"),
            ("Machine_Downtime_Events_MES", "SQL Server (MES)", "downtime_id", "event_date",
             ("downtime_type", ["PLANNED", "UNPLANNED", "CHANGEOVER"], None),
             [("downtime_minutes", "DOUBLE")], [("reason_code", "STRING")], (600_000, 1_800_000), "conform"),
            ("Plant_OEE_Hourly", "Snowflake EDW", "reading_id", "reading_date",
             ("shift", ["A", "B", "C"], None),
             [("availability", "DOUBLE"), ("performance", "DOUBLE"), ("quality_rate", "DOUBLE")],
             [], (8_000_000, 19_000_000), "conform"),
            ("Plant_Energy_Meter_Readings", "Azure Blob (IoT)", "meter_reading_id", "reading_date",
             ("meter_status", ["OK", "FAULT"], "FAULT"),
             [("kwh", "DOUBLE"), ("peak_kw", "DOUBLE")], [("meter_id", "STRING")],
             (25_000_000, 60_000_000), "conform"),
            ("Shift_Handover_Log", "Google Sheets", "entry_id", "shift_date",
             ("shift", ["A", "B", "C"], None),
             [("issues_logged", "LONG")], [("supervisor", "STRING")], (2_000, 9_000), "shadow"),
            ("Plant_Master_S4", "SAP S/4HANA", "plant_code", "opened_date",
             ("plant_status", ["ACTIVE", "IDLE"], None),
             [("capacity_units", "LONG")], [("plant_name", "STRING")], (40, 60), "raw"),
            ("Maintenance_Work_Orders", "IBM Maximo", "work_order_id", "reported_date",
             ("wo_status", ["OPEN", "IN_PROGRESS", "COMPLETE"], None),
             [("labor_hours", "DOUBLE"), ("parts_cost", "DECIMAL")], [], (400_000, 900_000), "raw"),
            ("Line_Speed_Targets_XLS", "Excel/Workbench", "target_id", "target_date",
             ("target_version", ["V1", "V2"], None),
             [("target_units_per_hour", "DOUBLE")], [], (200, 900), "raw"),
        ],
    },
    {
        "key": "quality", "label": "Quality", "team": "Quality Engineering Group",
        "dims": [("region", "STRING"), ("plant_id", "STRING"), ("supplier_id", "STRING")],
        "join_key": "supplier_id",
        "pages": ["Quality Overview", "Inspection & Defects", "Supplier Quality",
                  "Customer Complaints"],
        "entities": [
            ("Quality_Inspection_Results_LIMS", "Postgres (LIMS)", "inspection_id", "inspection_date",
             ("inspection_result", ["PASS", "FAIL", "REWORK"], None),
             [("sample_size", "LONG"), ("defects_found", "LONG")],
             [("inspector", "STRING")], (1_100_000, 2_600_000), "conform"),
            ("Quality_Nonconformance_Reports", "ServiceNow", "ncr_id", "opened_date",
             ("ncr_status", ["OPEN", "CONTAINED", "CLOSED"], None),
             [("defect_qty", "LONG"), ("cost_of_quality", "DECIMAL")],
             [("defect_category", "STRING")], (60_000, 140_000), "conform"),
            ("Customer_Quality_Complaints_SFDC", "Salesforce", "complaint_id", "received_date",
             ("complaint_status", ["NEW", "INVESTIGATING", "CLOSED"], None),
             [("complaint_qty", "LONG")], [("product_line", "STRING")], (25_000, 70_000), "conform"),
            ("Supplier_PPM_Monthly_S4", "SAP S/4HANA", "ppm_id", "period_date",
             ("ppm_status", ["FINAL", "PRELIMINARY"], None),
             [("parts_received", "LONG"), ("parts_rejected", "LONG")], [], (40_000, 90_000), "conform"),
            ("Quality_Audit_Findings_XLS", "Excel/Workbench", "finding_id", "audit_date",
             ("severity", ["MINOR", "MAJOR", "CRITICAL"], None),
             [("findings_count", "LONG")], [("auditor", "STRING")], (900, 3_500), "shadow"),
            ("Gauge_Calibration_Log", "Google Sheets", "gauge_id", "calibration_date",
             ("calibration_result", ["IN_TOLERANCE", "ADJUSTED", "FAILED"], None),
             [("drift_pct", "DOUBLE")], [], (1_500, 6_000), "raw"),
            ("Quality_Holds_WMS", "SQL Server (WMS)", "hold_id", "hold_date",
             ("hold_status", ["ON_HOLD", "RELEASED", "SCRAPPED"], None),
             [("held_qty", "LONG")], [], (30_000, 80_000), "raw"),
            ("Scrap_Reason_Codes_XLS", "Excel/Workbench", "reason_id", "updated_date",
             ("reason_group", ["MATERIAL", "MACHINE", "METHOD", "OPERATOR"], None),
             [("weight_factor", "DOUBLE")], [], (60, 200), "raw"),
        ],
    },
    {
        "key": "supply", "label": "Supply Chain", "team": "Supply Chain Analytics",
        "dims": [("region", "STRING"), ("supplier_id", "STRING"), ("commodity", "STRING")],
        "join_key": "supplier_id",
        "pages": ["Supply Chain Overview", "Procurement Spend", "Supplier Delivery",
                  "Inventory Health"],
        "entities": [
            ("Procurement_Purchase_Orders_S4", "SAP S/4HANA", "po_id", "po_date",
             ("po_status", ["OPEN", "RECEIVED", "CLOSED", "CANCELLED"], "CANCELLED"),
             [("po_amount", "DECIMAL"), ("po_qty", "LONG")], [("buyer", "STRING")],
             (1_800_000, 4_200_000), "conform"),
            ("Supplier_Goods_Receipts_S4", "SAP S/4HANA", "receipt_id", "receipt_date",
             ("receipt_status", ["POSTED", "REVERSED"], "REVERSED"),
             [("received_qty", "LONG"), ("late_days", "LONG")], [], (2_500_000, 5_500_000), "conform"),
            ("Supplier_Invoices_EBS", "Oracle EBS", "ap_invoice_id", "invoice_date",
             ("ap_status", ["OPEN", "PAID", "ON_HOLD"], None),
             [("invoice_amount", "DECIMAL")], [], (900_000, 2_200_000), "conform"),
            ("Supply_Inventory_Snapshot_WMS", "SQL Server (WMS)", "snapshot_id", "snapshot_date",
             ("stock_status", ["AVAILABLE", "QUARANTINE", "BLOCKED"], None),
             [("on_hand_qty", "LONG"), ("inventory_value", "DECIMAL")],
             [("warehouse_id", "STRING")], (6_000_000, 14_000_000), "conform"),
            ("Supplier_Risk_Scorecard_XLS", "Excel/Workbench", "score_id", "review_date",
             ("risk_tier", ["LOW", "MEDIUM", "HIGH"], None),
             [("risk_score", "DOUBLE")], [("reviewer", "STRING")], (400, 1_600), "shadow"),
            ("Supplier_Master_S4", "SAP S/4HANA", "vendor_id", "created_date",
             ("vendor_status", ["APPROVED", "PROBATION", "BLOCKED"], None),
             [("annual_spend", "DECIMAL")], [("supplier_name", "STRING")], (3_500, 7_000), "raw"),
            ("Commodity_Price_Index_EDI", "Amazon S3 (EDI drop)", "index_id", "price_date",
             ("index_source", ["LME", "CRU", "PLATTS"], None),
             [("index_price", "DOUBLE")], [], (20_000, 60_000), "raw"),
            ("Supply_Expedite_Requests", "Google Sheets", "request_id", "request_date",
             ("expedite_reason", ["STOCKOUT", "CUSTOMER", "QUALITY"], None),
             [("expedite_qty", "LONG")], [], (500, 2_500), "raw"),
        ],
    },
    {
        "key": "logistics", "label": "Logistics", "team": "Supply Chain Analytics",
        "dims": [("region", "STRING"), ("carrier_id", "STRING"), ("lane_id", "STRING")],
        "join_key": "carrier_id",
        "pages": ["Logistics Control Tower", "Freight Spend", "Carrier Performance",
                  "Dock & Yard"],
        "entities": [
            ("Freight_Shipments_OTM", "Oracle Transportation (OTM)", "shipment_id", "ship_date",
             ("shipment_status", ["PLANNED", "IN_TRANSIT", "DELIVERED", "EXCEPTION"], None),
             [("freight_cost", "DECIMAL"), ("weight_kg", "DOUBLE"), ("transit_days", "LONG")],
             [("mode", "STRING")], (1_600_000, 3_900_000), "conform"),
            ("Freight_Invoices_EDI", "Amazon S3 (EDI drop)", "freight_invoice_id", "invoice_date",
             ("audit_status", ["MATCHED", "DISPUTED", "PAID"], None),
             [("billed_amount", "DECIMAL"), ("accessorial_amount", "DECIMAL")], [],
             (1_400_000, 3_100_000), "conform"),
            ("Shipment_Dock_Appointments_WMS", "SQL Server (WMS)", "appointment_id", "appointment_date",
             ("appointment_status", ["BOOKED", "ARRIVED", "NO_SHOW"], None),
             [("dwell_minutes", "DOUBLE")], [("dock_door", "STRING")], (300_000, 800_000), "conform"),
            ("Freight_Carrier_Scorecards", "Snowflake EDW", "scorecard_id", "period_date",
             ("carrier_tier", ["PREFERRED", "APPROVED", "PROBATION"], None),
             [("on_time_pct", "DOUBLE"), ("claims_count", "LONG")], [], (6_000, 14_000), "conform"),
            ("Shipment_Expedite_Log", "Google Sheets", "expedite_id", "request_date",
             ("expedite_reason", ["STOCKOUT", "CUSTOMER", "QUALITY"], None),
             [("premium_freight", "DECIMAL")], [("requested_by", "STRING")], (1_000, 5_000), "shadow"),
            ("Freight_Lane_Master_XLS", "Excel/Workbench", "lane_code", "effective_date",
             ("lane_status", ["ACTIVE", "RETIRED"], None),
             [("benchmark_rate", "DECIMAL")], [], (300, 900), "raw"),
            ("Fuel_Surcharge_Table_XLS", "Excel/Workbench", "surcharge_id", "effective_date",
             ("fuel_index", ["DOE_DIESEL"], None),
             [("surcharge_pct", "DOUBLE")], [], (100, 400), "raw"),
            ("Freight_Carrier_Master_EBS", "Oracle EBS", "carrier_code", "created_date",
             ("carrier_status", ["ACTIVE", "INACTIVE"], None),
             [("insurance_limit", "DECIMAL")], [("carrier_name", "STRING")], (400, 1_100), "raw"),
        ],
    },
    {
        "key": "finance", "label": "Finance", "team": "Finance BI Team",
        "dims": [("region", "STRING"), ("cost_center", "STRING"), ("gl_account", "STRING")],
        "join_key": "cost_center",
        "pages": ["Finance Overview", "Cost Center Spend", "Budget vs Actual",
                  "Standard Cost"],
        "entities": [
            ("Finance_GL_Journal_Lines_EBS", "Oracle EBS", "journal_line_id", "posting_date",
             ("journal_status", ["POSTED", "UNPOSTED"], "UNPOSTED"),
             [("debit_amount", "DECIMAL"), ("credit_amount", "DECIMAL")], [],
             (9_000_000, 22_000_000), "conform"),
            ("Finance_Budget_vs_Actual_EBS", "Oracle EBS", "budget_line_id", "period_date",
             ("scenario", ["BUDGET", "FORECAST", "ACTUAL"], None),
             [("budget_amount", "DECIMAL"), ("actual_amount", "DECIMAL")], [], (200_000, 500_000), "conform"),
            ("Cost_Center_Expenses_Concur", "SAP Concur", "expense_id", "expense_date",
             ("expense_status", ["SUBMITTED", "APPROVED", "PAID", "REJECTED"], "REJECTED"),
             [("expense_amount", "DECIMAL")], [("expense_type", "STRING")], (700_000, 1_600_000), "conform"),
            ("Standard_Cost_Rollup_S4", "SAP S/4HANA", "cost_id", "effective_date",
             ("cost_status", ["CURRENT", "FUTURE"], None),
             [("material_cost", "DECIMAL"), ("labor_cost", "DECIMAL"), ("overhead_cost", "DECIMAL")],
             [("part_number", "STRING")], (80_000, 200_000), "conform"),
            ("Finance_FX_Rates_Manual_XLS", "Excel/Workbench", "rate_id", "rate_date",
             ("rate_type", ["SPOT", "AVERAGE"], None),
             [("fx_rate", "DOUBLE")], [("currency_pair", "STRING")], (2_000, 6_000), "shadow"),
            ("Fixed_Asset_Register_EBS", "Oracle EBS", "asset_id", "in_service_date",
             ("asset_status", ["IN_SERVICE", "RETIRED"], None),
             [("net_book_value", "DECIMAL")], [], (30_000, 70_000), "raw"),
            ("Finance_Headcount_Plan_XLS", "Excel/Workbench", "plan_line_id", "plan_date",
             ("plan_version", ["V1", "V2", "FINAL"], None),
             [("planned_fte", "DOUBLE")], [], (500, 1_800), "raw"),
            ("Finance_Accruals_Tracker", "Google Sheets", "accrual_id", "accrual_date",
             ("accrual_status", ["OPEN", "REVERSED"], None),
             [("accrual_amount", "DECIMAL")], [], (400, 2_000), "raw"),
        ],
    },
    {
        "key": "ehs", "label": "Safety & Workforce", "team": "EHS Operations",
        "dims": [("region", "STRING"), ("plant_id", "STRING"), ("department", "STRING")],
        "join_key": "plant_id",
        "pages": ["Plant Safety", "Workforce Headcount", "Training Compliance",
                  "Overtime & Labor"],
        "entities": [
            ("Plant_Safety_Incidents_Intelex", "Intelex", "incident_id", "incident_date",
             ("incident_status", ["REPORTED", "INVESTIGATING", "CLOSED"], None),
             [("lost_days", "LONG"), ("recordable_cases", "LONG")],
             [("incident_type", "STRING")], (9_000, 26_000), "conform"),
            ("Workforce_Headcount_Workday", "Workday", "position_id", "snapshot_date",
             ("employment_status", ["ACTIVE", "LEAVE", "TERMINATED"], None),
             [("fte", "DOUBLE"), ("base_pay", "DECIMAL")], [("job_family", "STRING")],
             (300_000, 700_000), "conform"),
            ("Workforce_Training_Completions_LMS", "Cornerstone LMS", "completion_id", "completion_date",
             ("completion_status", ["COMPLETE", "OVERDUE", "IN_PROGRESS"], None),
             [("training_hours", "DOUBLE")], [("course_code", "STRING")], (700_000, 1_500_000), "conform"),
            ("Workforce_Overtime_Kronos", "UKG Kronos", "timecard_id", "work_date",
             ("pay_code", ["REG", "OT", "DT"], None),
             [("hours_worked", "DOUBLE"), ("overtime_cost", "DECIMAL")], [], (4_000_000, 9_000_000), "conform"),
            ("Plant_Near_Miss_Reports", "Google Sheets", "report_id", "report_date",
             ("hazard_category", ["SLIP", "EQUIPMENT", "ERGONOMIC", "CHEMICAL"], None),
             [("near_miss_count", "LONG")], [("reported_by", "STRING")], (1_500, 7_000), "shadow"),
            ("Workforce_Exit_Survey_XLS", "Excel/Workbench", "survey_id", "exit_date",
             ("exit_reason", ["PAY", "SCHEDULE", "MANAGER", "RELOCATION"], None),
             [("tenure_months", "LONG")], [], (600, 2_400), "raw"),
            ("Plant_PPE_Inventory", "Google Sheets", "ppe_item_id", "count_date",
             ("ppe_status", ["OK", "LOW", "OUT"], None),
             [("on_hand_units", "LONG")], [], (300, 1_200), "raw"),
            ("Workforce_Org_Hierarchy_Workday", "Workday", "org_unit_id", "effective_date",
             ("org_status", ["ACTIVE", "INACTIVE"], None),
             [("span_of_control", "LONG")], [], (2_000, 5_000), "raw"),
        ],
    },
]

# Writeback forms: (domain key, dataset name, source system, entity tuple tail)
WRITEBACK_FORMS = [
    ("finance", "CapEx_Request_Form", "Domo App/Form (writeback)", "capex_request_id", "request_date",
     ("approval_status", ["SUBMITTED", "APPROVED", "REJECTED", "ON_HOLD"], None),
     [("requested_amount", "DECIMAL"), ("approved_amount", "DECIMAL")], [("project_name", "STRING")],
     (2_000, 9_000), "CapEx Request Intake (+writeback)", "CapEx Request Portal"),
    ("quality", "Quality_8D_Corrective_Action_Form", "Domo Webform (writeback)", "action_id", "opened_date",
     ("d_step", ["D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8"], None),
     [("containment_cost", "DECIMAL"), ("days_open_target", "LONG")], [("owner_email", "STRING")],
     (1_200, 5_000), "Quality 8D Corrective Action Intake (+writeback)", "8D Corrective Actions"),
]

FIRST = ["Avery", "Jordan", "Priya", "Marcus", "Elena", "Tomas", "Grace", "Hiro", "Nadia", "Owen",
         "Lucia", "Darnell", "Mei", "Rafael", "Sofia", "Kwame", "Ingrid", "Dev", "Hannah", "Mateo",
         "Chloe", "Andre", "Yuki", "Fatima", "Liam", "Rosa", "Bjorn", "Amara", "Caleb", "Leila",
         "Noah", "Zara", "Ethan", "Ana", "Victor", "Imani", "Felix", "Mira", "Samuel", "Tessa"]
LAST = ["Brennan", "Okafor", "Lindqvist", "Ramirez", "Kowalski", "Haddad", "Nakamura", "Petrov",
        "Fitzgerald", "Mensah", "Duarte", "Sorensen", "Achebe", "Moreau", "Castellanos", "Iyer",
        "Whitfield", "Novak", "Tanaka", "Abernathy", "Quintero", "Holloway", "Varga", "Osei",
        "Delacroix", "Brandt", "Morales", "Ishikawa", "Kerrigan", "Salazar"]
CARD_TYPES = ["kpi", "line", "bar", "table", "stacked_bar", "pie", "pivot", "gauge", "map"]


# --------------------------------------------------------------------------- #
def generate_tenant(seed: int = 7, as_of: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """Build the demo tenant as a snapshot dict (see module docstring)."""
    if as_of is None:
        now = datetime.datetime.now(datetime.timezone.utc)
        as_of = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=datetime.timezone.utc)
    return _Gen(seed, as_of).build()


def _stem(col: str) -> str:
    return re.sub(r"_(date|at)$", "", col)


def _title(s: str) -> str:
    s = re.sub(r"_(EBS|S4|SFDC|SNOW|MES|WMS|XLS|LIMS|OTM|EDI)$", "", s)
    return s.replace("_", " ").strip()


def _human(col: str) -> str:
    return col.replace("_", " ").title().replace("Qty", "Qty").replace("Pct", "%")


class _Gen:
    def __init__(self, seed: int, as_of: datetime.datetime):
        self.seed = seed
        self.rng = random.Random(seed)
        self.as_of = as_of
        self.datasets: List[Dict[str, Any]] = []
        self.dataflows: List[Dict[str, Any]] = []
        self.cards: List[Dict[str, Any]] = []
        self.pages: List[Dict[str, Any]] = []
        self.flow_docs: Dict[str, Dict[str, Any]] = {}     # df id -> dataflow JSON
        self.cols: Dict[str, List[Col]] = {}               # ds id -> columns
        self.ds_by_id: Dict[str, Dict[str, Any]] = {}
        self.df_by_output: Dict[str, Dict[str, Any]] = {}
        self.cards_by_ds: Dict[str, List[Dict[str, Any]]] = {}
        self.bm_pool: Dict[str, List[Dict[str, Any]]] = {}
        self._ids: set = set()
        self._next_df = 2100
        people = [f"{f} {l}" for f in FIRST for l in LAST]
        self.rng.shuffle(people)
        self.individuals = [{"id": self._num_id(1_000_000, 9_999_999), "name": n} for n in people[:45]]
        self.users = self.individuals + [
            {"id": self._num_id(1_000_000, 9_999_999), "name": n} for n in people[45:75]]
        self.teams: Dict[str, Dict[str, str]] = {}

    # -- ids / time ------------------------------------------------------- #
    def _num_id(self, lo: int, hi: int) -> str:
        while True:
            v = str(self.rng.randint(lo, hi))
            if v not in self._ids:
                self._ids.add(v)
                return v

    def _uuid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def _df_id(self) -> str:
        self._next_df += self.rng.randint(1, 9)
        return str(self._next_df)

    def _ts(self, days_ago: float) -> str:
        return (self.as_of - datetime.timedelta(days=days_ago)).isoformat()

    def _team(self, name: str) -> Dict[str, str]:
        if name not in self.teams:
            self.teams[name] = {"id": self._num_id(100, 999), "name": name}
        return self.teams[name]

    def _person(self) -> Dict[str, str]:
        return dict(self.rng.choice(self.individuals))

    # -- governance helpers ---------------------------------------------- #
    @staticmethod
    def _source_class(src: str) -> str:
        from ..core.governance import classify_source
        return classify_source(src)

    def _gov_for_source(self, src: str) -> str:
        c = self._source_class(src)
        return {"managed": "governed", "manual": "shadow", "app": "shadow"}.get(c, "uncertain")

    # -- datasets --------------------------------------------------------- #
    def _add_dataset(self, name: str, src: str, cols: List[Col], rows: int, owner: Dict[str, str],
                     gov: str, desc: str, lag_days: float, created_days_ago: float) -> str:
        ds_id = self._uuid()
        rec = {
            "id": ds_id, "name": name, "description": desc,
            "rows": rows, "columns": len(cols), "owner": dict(owner),
            "dataCurrentAt": self._ts(lag_days), "createdAt": self._ts(created_days_ago),
            "updatedAt": self._ts(lag_days), "pdpEnabled": self.rng.random() < 0.15,
            "schema": {"columns": [{"name": c, "type": t} for c, t in cols]},
            "_source_system": src, "_governance": gov,
        }
        self.datasets.append(rec)
        self.ds_by_id[ds_id] = rec
        self.cols[ds_id] = list(cols)
        return ds_id

    # -- Magic ETL builders ----------------------------------------------- #
    def _new_flow(self, name: str, desc: str, inputs: List[str]) -> Dict[str, Any]:
        return {"name": name, "description": desc, "inputs": inputs, "actions": [], "n": 0}

    def _act(self, f, atype: str, name: str, deps: Sequence[str] = (), **kw) -> str:
        f["n"] += 1
        aid = f"a{f['n']}"
        a = {"id": aid, "type": atype, "name": name}
        if deps:
            a["dependsOn"] = list(deps)
        a.update(kw)
        f["actions"].append(a)
        return aid

    def _load(self, f, ds_id: str) -> str:
        return self._act(f, "LoadFromVault", f"Load {self.ds_by_id[ds_id]['name']}",
                         dataSourceId=ds_id)

    def _derive(self, cols: List[Col], ent: Dict[str, Any]) -> Tuple[List[Dict[str, str]], List[Col]]:
        """Formula columns a conform step adds (date math lives in the ETL)."""
        d = ent["date"]
        stem = _stem(d)
        forms = [{"outputColumn": f"{stem}_month", "expression": f"DATE_TRUNC('MONTH', `{d}`)"},
                 {"outputColumn": f"days_since_{stem}", "expression": f"DATEDIFF(CURRENT_DATE(), `{d}`)"}]
        out: List[Col] = [(f"{stem}_month", "DATE"), (f"days_since_{stem}", "LONG")]
        scol, svals, _drop = ent["status"]
        flag_val = svals[-2] if len(svals) > 2 else svals[0]
        flag = f"is_{flag_val.lower()}"
        forms.append({"outputColumn": flag,
                      "expression": f"CASE WHEN `{scol}` = '{flag_val}' THEN 1 ELSE 0 END"})
        out.append((flag, "LONG"))
        nums = [c for c, t in ent["measures"] if t in ("LONG", "DECIMAL")]
        if len(nums) >= 2 and self.rng.random() < 0.6:
            a, b = nums[0], nums[1]
            forms.append({"outputColumn": f"{a}_to_{b}_ratio",
                          "expression": f"COALESCE(`{a}`, 0) / NULLIF(`{b}`, 0)"})
            out.append((f"{a}_to_{b}_ratio", "DOUBLE"))
        return forms, out

    def _conform(self, f, ent: Dict[str, Any], src_ds: str) -> List[Col]:
        cols = self.cols[src_ds]
        a = self._load(f, src_ds)
        scol, svals, drop = ent["status"]
        if drop:
            a = self._act(f, "Filter", f"Exclude {drop.lower()} records", [a],
                          filters=[{"column": scol, "operator": "NOT_IN", "values": [drop]}],
                          filterCombination="AND")
        a = self._act(f, "Filter", "Last 3 fiscal years", [a],
                      filters=[{"column": ent["date"], "operator": "GREATER_THAN_EQUAL",
                                "value": "2023-01-01"}], filterCombination="AND")
        forms, derived = self._derive(cols, ent)
        a = self._act(f, "AddFormula", "Derive month, aging and flags", [a], formulas=forms)
        keep = [c for c in cols if c[0] not in [x for x, _ in ent["extra"]][1:]] + derived
        a = self._act(f, "SelectValues", "Conformed columns", [a],
                      selectedColumns=[c for c, _ in keep])
        f["_last"] = a
        return keep

    def _aggs(self, cols: List[Col], id_col: Optional[str], prefix: str = "") -> Tuple[List[Dict], List[Col]]:
        aggs, out = [], []
        if id_col:
            n = f"{prefix}{_stem(id_col).replace('_id', '')}_count"
            aggs.append({"outputColumn": n, "function": "COUNT", "column": id_col})
            out.append((n, "LONG"))
        for c, t in cols:
            if c.startswith("days_since_") or c.endswith("_ratio"):
                if c.startswith("days_since_"):
                    n = f"{prefix}avg_{c}"
                    aggs.append({"outputColumn": n, "function": "AVG", "column": c})
                    out.append((n, "DOUBLE"))
                continue
            if c.startswith("is_"):
                n = f"{prefix}{c[3:]}_count"
                aggs.append({"outputColumn": n, "function": "SUM", "column": c})
                out.append((n, "LONG"))
            elif t in ("LONG", "DECIMAL"):
                n = f"{prefix}total_{c}"
                aggs.append({"outputColumn": n, "function": "SUM", "column": c})
                out.append((n, t))
            elif t == "DOUBLE":
                n = f"{prefix}avg_{c}"
                aggs.append({"outputColumn": n, "function": "AVG", "column": c})
                out.append((n, "DOUBLE"))
        return aggs, out

    def _summary(self, f, conf_ds: str, ent: Dict[str, Any], dom: Dict[str, Any]) -> List[Col]:
        cols = self.cols[conf_ds]
        month = f"{_stem(ent['date'])}_month"
        a = self._load(f, conf_ds)
        scol, svals, _ = ent["status"]
        if self.rng.random() < 0.5 and len(svals) > 2:
            a = self._act(f, "Filter", "Reportable statuses", [a],
                          filters=[{"column": scol, "operator": "IN", "values": svals[:-1]}],
                          filterCombination="AND")
        gcols = ["region", dom["dims"][1][0], month]
        aggs, out = self._aggs(cols, ent["id"])
        a = self._act(f, "GroupBy", f"Rollup by {', '.join(gcols)}", [a],
                      groupByColumns=gcols, aggregations=aggs)
        types = dict(cols)
        res: List[Col] = [(g, types.get(g, "STRING")) for g in gcols] + out
        count_col = out[0][0]
        rates = [c for c, _ in out if c.endswith("_count") and c != count_col]
        if rates:
            r = rates[0]
            rc = r.replace("_count", "_rate")
            a = self._act(f, "AddFormula", "Rates", [a], formulas=[
                {"outputColumn": rc, "expression": f"`{r}` / NULLIF(`{count_col}`, 0)"}])
            res.append((rc, "DOUBLE"))
        a = self._act(f, "SelectValues", "Publish columns", [a], selectedColumns=[c for c, _ in res])
        f["_last"] = a
        return res

    def _sql_summary(self, conf_ds: str, ent: Dict[str, Any], dom: Dict[str, Any]) -> Tuple[str, List[Col]]:
        cols = self.cols[conf_ds]
        month = f"{_stem(ent['date'])}_month"
        gcols = ["region", dom["dims"][1][0], month]
        aggs, out = self._aggs(cols, ent["id"])
        types = dict(cols)
        res = [(g, types.get(g, "STRING")) for g in gcols] + out
        table = self.ds_by_id[conf_ds]["name"].lower().replace(" | ", "_").replace(" ", "_")
        sel = ",\n  ".join(gcols + [f"{a['function']}({a['column']}) AS {a['outputColumn']}" for a in aggs])
        sql = (f"SELECT\n  {sel}\nFROM `{table}`\n"
               f"WHERE {ent['date']} >= DATE_SUB(CURDATE(), INTERVAL 24 MONTH)\n"
               f"GROUP BY {', '.join(gcols)}")
        return sql, res

    def _blend(self, f, left: Tuple[str, Dict], right: Tuple[str, Dict], key: str) -> List[Col]:
        (lds, lent), (rds, rent) = left, right
        la = self._load(f, lds)
        ra = self._load(f, rds)
        laggs, lout = self._aggs(self.cols[lds], lent["id"])
        rprefix = _stem(rent["id"]).replace("_id", "") + "_"
        raggs, rout = self._aggs(self.cols[rds], rent["id"], prefix=rprefix)
        raggs, rout = raggs[:3], rout[:3]
        lg = self._act(f, "GroupBy", f"{_title(self.ds_by_id[lds]['name'])} by {key}", [la],
                       groupByColumns=["region", key], aggregations=laggs)
        rg = self._act(f, "GroupBy", f"{_title(self.ds_by_id[rds]['name'])} by {key}", [ra],
                       groupByColumns=[key], aggregations=raggs)
        j = self._act(f, "MergeJoin", f"Join on {key}", [lg, rg], joinType="LEFT",
                      leftKeys=[key], rightKeys=[key])
        res: List[Col] = [("region", "STRING"), (key, "STRING")] + lout + rout
        num_l = next((c for c, t in lout if t in NUMERIC and not c.endswith("_count")), lout[0][0])
        num_r = rout[0][0]
        rc = f"{num_l}_per_{num_r}"
        a = self._act(f, "AddFormula", "Cross-source ratio", [j], formulas=[
            {"outputColumn": rc, "expression": f"COALESCE(`{num_l}`, 0) / NULLIF(`{num_r}`, 0)"}])
        res.append((rc, "DOUBLE"))
        a = self._act(f, "SelectValues", "Blend columns", [a], selectedColumns=[c for c, _ in res])
        f["_last"] = a
        return res

    def _exec(self, f, marts: List[Tuple[str, str]]) -> List[Col]:
        """Executive rollup across domains, joined on region."""
        res: List[Col] = [("region", "STRING")]
        prev = None
        for dom_key, ds in marts:
            a = self._load(f, ds)
            cols = self.cols[ds]
            picks = [(c, t) for c, t in cols if t in NUMERIC and (c.startswith("total_") or c.endswith("_count"))][:2]
            aggs = [{"outputColumn": f"{dom_key}_{c}", "function": "SUM", "column": c} for c, _ in picks]
            g = self._act(f, "GroupBy", f"{dom_key.title()} by region", [a],
                          groupByColumns=["region"], aggregations=aggs)
            res += [(f"{dom_key}_{c}", t) for c, t in picks]
            prev = g if prev is None else self._act(
                f, "MergeJoin", f"Join {dom_key} on region", [prev, g], joinType="LEFT",
                leftKeys=["region"], rightKeys=["region"])
        nums = [c for c, _ in res[1:]]
        a = self._act(f, "AddFormula", "Scorecard ratios", [prev], formulas=[
            {"outputColumn": "cross_domain_index",
             "expression": f"COALESCE(`{nums[0]}`, 0) / NULLIF(`{nums[-1]}`, 0)"}])
        res.append(("cross_domain_index", "DOUBLE"))
        a = self._act(f, "SelectValues", "Scorecard columns", [a], selectedColumns=[c for c, _ in res])
        f["_last"] = a
        return res

    # -- register a built flow -------------------------------------------- #
    def _finish_flow(self, f, out_name: str, out_cols: List[Col], *, dom: Dict[str, Any],
                     owner: Dict[str, str], cadence: str, gov: str, rows: int,
                     db_type: str = "MAGIC", sql: Optional[str] = None,
                     writeback: bool = False, df_id: Optional[str] = None) -> Dict[str, Any]:
        df_id = df_id or self._df_id()
        lag = {"hourly": 0.05, "4x/day": 0.2, "daily": 0.8, "weekly": 4, "monthly": 15,
               "manual": 60, "on-submit": 1.5}.get(cadence, 2)
        out_ds = self._add_dataset(
            out_name, "Domo (derived)", out_cols, rows, owner, gov,
            f"Output of the '{f['name']}' DataFlow. {f['description']}",
            lag_days=lag + self.rng.random(), created_days_ago=self.rng.randint(200, 1500))
        if db_type == "MAGIC":
            self._act(f, "PublishToVault", f"Publish {out_name}", [f["_last"]],
                      dataSourceId=out_ds, dataSourceName=out_name)
        doc = {
            "id": df_id, "name": f["name"], "description": f["description"],
            "databaseType": db_type, "enabled": cadence != "manual" or self.rng.random() < 0.5,
            "inputs": [{"dataSourceId": i, "dataSourceName": self.ds_by_id[i]["name"],
                        "executeFlowWhenUpdated": k == 0 and cadence not in ("manual",)}
                       for k, i in enumerate(f["inputs"])],
            "outputs": [{"dataSourceId": out_ds, "dataSourceName": out_name}],
            "actions": f["actions"] if db_type == "MAGIC" else [],
        }
        if sql:
            doc["sql"] = sql
        rec = {
            "id": df_id, "name": f["name"], "databaseType": db_type,
            "inputDatasetIds": list(f["inputs"]), "outputDatasetIds": [out_ds],
            "actionCount": len(doc["actions"]), "owner": dict(owner),
            "runCadence": cadence, "_governance": gov, "_triplet_lineage_id": df_id,
            "_domain": dom["key"],
        }
        if writeback:
            rec["_has_writeback"] = True
        self.dataflows.append(rec)
        self.flow_docs[df_id] = doc
        self.df_by_output[out_ds] = rec
        return rec

    # -- cards / beast modes ---------------------------------------------- #
    def _pool(self, ds_id: str) -> List[Dict[str, Any]]:
        if ds_id in self.bm_pool:
            return self.bm_pool[ds_id]
        cols = self.cols[ds_id]
        pool: List[Dict[str, Any]] = []
        ids = [c for c, t in cols if c.endswith("_id") and t == "STRING" and c != "region"]
        nums = [(c, t) for c, t in cols if t in NUMERIC]
        for c, t in nums:
            if t == "DOUBLE":
                pool.append({"name": f"Avg {_human(c)}", "expression": f"AVG(`{c}`)",
                             "format": {"type": "number", "precision": 2}})
            else:
                fmt = {"type": "currency", "currency": "USD"} if t == "DECIMAL" else {"type": "number"}
                pool.append({"name": f"Total {_human(c)}", "expression": f"SUM(`{c}`)", "format": fmt})
        if ids:
            pool.append({"name": f"Distinct {_human(ids[0][:-3])}s",
                         "expression": f"COUNT(DISTINCT `{ids[0]}`)", "format": {"type": "number"}})
        sums = [c for c, t in nums if t in ("LONG", "DECIMAL")]
        if len(sums) >= 2:
            a, b = sums[0], sums[1]
            pool.append({"name": f"{_human(a)} per {_human(b)}",
                         "expression": f"SUM(`{a}`) / NULLIF(SUM(`{b}`), 0)",
                         "format": {"type": "number", "precision": 3}})
        aging = [c for c, _ in cols if c.startswith("days_since_")]
        if aging:
            pool.append({"name": "Aged > 30 Days",
                         "expression": f"SUM(CASE WHEN `{aging[0]}` > 30 THEN 1 ELSE 0 END)",
                         "format": {"type": "number"}})
        flags = [c for c, _ in cols if c.startswith("is_")]
        count = next((c for c, _ in cols if c.endswith("_count")), None)
        if flags and ids:
            pool.append({"name": f"% {_human(flags[0][3:])}",
                         "expression": f"SUM(`{flags[0]}`) / NULLIF(COUNT(`{ids[0]}`), 0)",
                         "format": {"type": "percent", "precision": 1}})
        elif count and len(sums) >= 1 and sums[0] != count:
            pool.append({"name": f"{_human(sums[0])} per Record",
                         "expression": f"SUM(`{sums[0]}`) / NULLIF(SUM(`{count}`), 0)",
                         "format": {"type": "number", "precision": 2}})
        if nums:
            c = nums[0][0]
            pool.append({"name": f"Peak {_human(c)}", "expression": f"MAX(`{c}`)",
                         "format": {"type": "number"}})
            pool.append({"name": f"North America {_human(c)}",
                         "expression": f"SUM(CASE WHEN `region` = 'North America' THEN `{c}` ELSE 0 END)",
                         "format": {"type": "number"}})
        self.bm_pool[ds_id] = pool
        return pool

    def _add_card(self, ds_id: str, title: str, dom_key: str, ctype: Optional[str] = None,
                  max_bm: int = 6) -> Dict[str, Any]:
        pool = self._pool(ds_id)
        k = min(len(pool), self.rng.randint(1, max_bm))
        bms = [dict(b) for b in self.rng.sample(pool, k)] if pool else []
        filters = []
        if self.rng.random() < 0.18:
            filters = [{"column": "region", "operator": "IN",
                        "values": self.rng.sample(REGIONS, self.rng.randint(1, 2))}]
        card = {
            "id": self._num_id(1_000_000_000, 1_999_999_999),
            "title": title, "type": ctype or self.rng.choice(CARD_TYPES),
            "pageId": "", "boundDatasetIds": [ds_id], "beastModeCount": len(bms),
            "_governance": self.ds_by_id[ds_id]["_governance"], "_value_domain": dom_key,
            "_beastModes": bms, "_filters": filters,
        }
        self.cards.append(card)
        self.cards_by_ds.setdefault(ds_id, []).append(card)
        return card

    def _add_page(self, name: str, cards: List[Dict[str, Any]], owner: Dict[str, str],
                  gov: str) -> Dict[str, Any]:
        page = {"id": self._num_id(100_000_000, 1_999_999_999), "name": name,
                "owner": dict(owner), "cardIds": [c["id"] for c in cards], "_governance": gov}
        for c in cards:
            if not c["pageId"]:
                c["pageId"] = page["id"]
        self.pages.append(page)
        return page

    # -- main build -------------------------------------------------------- #
    def build(self) -> Dict[str, Any]:
        rng = self.rng
        sql_quota = {"aftersales": 1, "customer": 2, "manufacturing": 2, "quality": 1,
                     "supply": 1, "logistics": 1, "finance": 1, "ehs": 1}
        dom_cards: Dict[str, List[Dict[str, Any]]] = {}
        summaries_by_dom: Dict[str, List[str]] = {}
        conformed_all: List[Tuple[str, Dict, Dict]] = []   # (ds, ent, dom)
        copy_sources: List[Tuple[Dict, str, Dict, Dict]] = []

        for dom in DOMAINS:
            team = self._team(dom["team"])
            cards: List[Dict[str, Any]] = []
            conformed: List[Tuple[str, Dict[str, Any]]] = []
            raw_ents: List[Tuple[str, Dict[str, Any]]] = []
            for (name, src, idc, datec, status, measures, extra, rows, role) in dom["entities"]:
                ent = {"name": name, "src": src, "id": idc, "date": datec, "status": status,
                       "measures": measures, "extra": extra, "role": role}
                cols: List[Col] = [(idc, "STRING"), (datec, "DATE")] + list(dom["dims"]) + \
                    [(status[0], "STRING")] + list(measures) + list(extra)
                shadow = role == "shadow" or self._source_class(src) in ("manual", "app")
                owner = self._person() if shadow else team
                gov = self._gov_for_source(src)
                ds = self._add_dataset(
                    name, src, cols, rng.randint(*rows), owner, gov,
                    f"{_title(name)} extracted from {src}"
                    + (" — hand-maintained file." if shadow else " via scheduled connector."),
                    lag_days=rng.uniform(0.05, 3) if not shadow else rng.uniform(3, 40),
                    created_days_ago=rng.randint(400, 2400))
                if role in ("conform", "shadow"):
                    f = self._new_flow(f"{_title(name)} | Conformed",
                                       f"Cleans and conforms {_title(name).lower()} for reporting.", [ds])
                    out_cols = self._conform(f, ent, ds)
                    cadence = rng.choice(["weekly", "manual"]) if shadow else rng.choice(
                        ["hourly", "4x/day", "daily", "daily"])
                    rec = self._finish_flow(f, f"{_title(name)} | Conformed", out_cols, dom=dom,
                                            owner=owner, cadence=cadence,
                                            gov="shadow" if shadow else "governed",
                                            rows=int(self.ds_by_id[ds]["rows"] * rng.uniform(0.6, 0.95)))
                    conformed.append((rec["outputDatasetIds"][0], ent))
                    conformed_all.append((rec["outputDatasetIds"][0], ent, dom))
                else:
                    raw_ents.append((ds, ent))

            # summaries over the first three conformed sets (some as SQL DataFlows)
            n_sql = sql_quota[dom["key"]]
            summaries = []
            for k, (cds, ent) in enumerate(conformed[:3]):
                subj = _title(ent["name"])
                by = dom["dims"][1][0].replace("_", " ").title()
                fname = f"{subj} Summary by Region & {by}"
                if k >= 3 - n_sql:
                    f = self._new_flow(fname + " (SQL)", f"Monthly {subj.lower()} rollup written in SQL.", [cds])
                    sql, out_cols = self._sql_summary(cds, ent, dom)
                    rec = self._finish_flow(f, f"{subj} Monthly Summary", out_cols, dom=dom, owner=team,
                                            cadence="daily", gov="governed", rows=rng.randint(2_000, 60_000),
                                            db_type="SQL", sql=sql)
                else:
                    f = self._new_flow(fname, f"Monthly {subj.lower()} KPIs by region.", [cds])
                    out_cols = self._summary(f, cds, ent, dom)
                    rec = self._finish_flow(f, f"{subj} Monthly Summary", out_cols, dom=dom, owner=team,
                                            cadence=rng.choice(["daily", "4x/day"]), gov="governed",
                                            rows=rng.randint(2_000, 60_000))
                out = rec["outputDatasetIds"][0]
                summaries.append(out)
                copy_sources.append((rec, cds, ent, dom))
                for t in (f"{subj} KPIs", f"{subj} Trend", f"{subj} by Region"):
                    cards.append(self._add_card(out, t, dom["key"]))
            summaries_by_dom[dom["key"]] = summaries

            # one cross-source blend (governed + spreadsheet = classic Domo)
            (lds, lent), (rds, rent) = conformed[3], conformed[4]
            key = dom["join_key"]
            f = self._new_flow(f"{dom['label']} Blend: {_title(lent['name'])} + {_title(rent['name'])}",
                               f"Blends {_title(lent['name']).lower()} with {_title(rent['name']).lower()} by {key}.",
                               [lds, rds])
            out_cols = self._blend(f, (lds, lent), (rds, rent), key)
            rec = self._finish_flow(f, f"{dom['label']} {key.replace('_', ' ').title()} Scorecard", out_cols,
                                    dom=dom, owner=self._person(), cadence="weekly", gov="shadow",
                                    rows=rng.randint(200, 6_000))
            bo = rec["outputDatasetIds"][0]
            for t in (f"{dom['label']} Scorecard", f"{dom['label']} Scorecard Detail",
                      f"{key.replace('_', ' ').title()} Ranking"):
                cards.append(self._add_card(bo, t, dom["key"]))
            # a couple of cards straight on conformed + raw sets
            for cds, ent in conformed[:2]:
                cards.append(self._add_card(cds, f"{_title(ent['name'])} Detail", dom["key"], "table", 3))
            for ds, ent in raw_ents[:2]:
                cards.append(self._add_card(ds, f"{_title(ent['name'])} Snapshot", dom["key"], None, 3))
            dom_cards[dom["key"]] = cards

            # pages: 4 per domain, cards chunked, a few shared across pages
            order = list(cards)
            rng.shuffle(order)
            sizes = [len(order) // 4 + (1 if i < len(order) % 4 else 0) for i in range(4)]
            pos = 0
            for i, pname in enumerate(dom["pages"]):
                chunk = order[pos:pos + sizes[i]]
                pos += sizes[i]
                if i and rng.random() < 0.6:
                    chunk = chunk + [rng.choice(order[:sizes[0]])]
                self._add_page(pname, chunk, team, "governed")

        # writeback forms (+ app pages)
        for (dkey, name, src, idc, datec, status, measures, extra, rows, flow_name, page_name) in WRITEBACK_FORMS:
            dom = next(d for d in DOMAINS if d["key"] == dkey)
            owner = self._person()
            ent = {"name": name, "src": src, "id": idc, "date": datec, "status": status,
                   "measures": measures, "extra": extra, "role": "app"}
            cols = [(idc, "STRING"), (datec, "DATE")] + list(dom["dims"]) + [(status[0], "STRING")] + \
                list(measures) + list(extra)
            ds = self._add_dataset(name, src, cols, rng.randint(*rows), owner, "shadow",
                                   f"Records submitted through the {page_name} form; written back to Domo.",
                                   lag_days=rng.uniform(0.1, 2), created_days_ago=rng.randint(300, 1200))
            f = self._new_flow(flow_name, f"Processes {page_name.lower()} submissions and writes status back.", [ds])
            out_cols = self._conform(f, ent, ds)
            rec = self._finish_flow(f, f"{_title(name)} | Processed", out_cols, dom=dom, owner=owner,
                                    cadence="on-submit", gov="shadow", rows=rng.randint(*rows),
                                    writeback=True)
            out = rec["outputDatasetIds"][0]
            wc = [self._add_card(out, f"{page_name} Queue", dkey, "table", 3),
                  self._add_card(out, f"{page_name} Status", dkey, "kpi", 4)]
            self._add_page(page_name, wc, owner, "shadow")

        # executive scorecards across domains (deepest lineage)
        exec_cards = []
        exec_defs = [("Executive Scorecard - Operations", ["manufacturing", "quality", "ehs"]),
                     ("Executive Scorecard - Commercial", ["customer", "aftersales", "finance"]),
                     ("Executive Scorecard - Supply Network", ["supply", "logistics", "quality"])]
        exec_team = self._team("Data Platform Team")
        for name, doms in exec_defs:
            marts = [(d, summaries_by_dom[d][0]) for d in doms]
            f = self._new_flow(name, "Cross-domain executive rollup by region.", [m for _, m in marts])
            out_cols = self._exec(f, marts)
            rec = self._finish_flow(f, name.replace(" - ", " "), out_cols,
                                    dom={"key": "executive", "label": "Executive"},
                                    owner=exec_team, cadence="daily", gov="governed",
                                    rows=len(REGIONS))
            out = rec["outputDatasetIds"][0]
            for t in ("Headline KPIs", "Regional Comparison", "Month over Month"):
                exec_cards.append(self._add_card(out, f"{name.split(' - ')[1]} {t}", "executive", None, 5))
        self._add_page("Executive Scorecard", exec_cards[:5], exec_team, "governed")
        self._add_page("Regional Ops Review", exec_cards[3:8], exec_team, "governed")
        self._add_page("Board Pack - Monthly", [exec_cards[0], exec_cards[4], exec_cards[8]] +
                       [dom_cards["finance"][0], dom_cards["customer"][0]], exec_team, "governed")

        # copy-of-copy duplicates (identical input sets → dedup clusters)
        dormant_cards = []
        picks = rng.sample([c for c in copy_sources if c[0]["databaseType"] == "MAGIC"], 3)
        for n, (orig, cds, ent, dom) in enumerate(picks):
            owner = self._person()
            for suffix in (["(copy)", "COPY Jun2025"] if n == 0 else ["(copy)"]):
                f = self._new_flow(f"{orig['name']} {suffix}", "Copied for a one-off analysis.", [cds])
                out_cols = self._summary(f, cds, ent, dom)
                rec = self._finish_flow(f, f"{_title(ent['name'])} Monthly Summary {suffix}", out_cols,
                                        dom=dom, owner=owner, cadence="manual", gov="shadow",
                                        rows=rng.randint(2_000, 60_000))
                if suffix == "(copy)":
                    dormant_cards.append(self._add_card(rec["outputDatasetIds"][0],
                                                        f"{_title(ent['name'])} KPIs (copy)", dom["key"]))

        # legacy / orphan datasets nobody uses (retire candidates)
        legacy = []
        base_raw = [d for d in list(self.datasets) if d["_source_system"] != "Domo (derived)"]
        tags = ["_ARCHIVE_2022", "_bkp_2023", " (old connector)", "_TEST", " - Copy of export.xlsx",
                "_FY23_FINAL_v2", "_sandbox"]
        for i in range(48):
            src_ds = base_raw[i % len(base_raw)]
            tag = tags[i % len(tags)]
            src = "Excel/Workbench" if "xlsx" in tag else src_ds["_source_system"]
            name = src_ds["name"] + tag
            if any(d["name"] == name for d in self.datasets):
                name += f"_{i}"
            legacy.append(self._add_dataset(
                name, src, self.cols[src_ds["id"]], int(src_ds["rows"] * rng.uniform(0.05, 0.6)),
                self._person(), self._gov_for_source(src), "Legacy copy; no active consumers.",
                lag_days=rng.uniform(180, 900), created_days_ago=rng.randint(900, 2400)))
        for i in range(3):
            ds = legacy[i * 5]
            dormant_cards.append(self._add_card(ds, f"{self.ds_by_id[ds]['name']} (old)", "unknown", "table", 2))
        sandbox_owner = self._person()
        self._add_page("Q3 2024 Ops Review (old)", dormant_cards[:3], sandbox_owner, "shadow")
        self._add_page(f"Sandbox - {sandbox_owner['name'].split()[0]}", dormant_cards[3:], sandbox_owner, "shadow")
        plant_page = next(p for p in self.pages if p["name"] == "Plant Operations")
        self._add_page("Copy of Plant Operations", [c for c in self.cards if c["id"] in plant_page["cardIds"]][:3],
                       sandbox_owner, "shadow")

        # orphan cards (built, never put on a page)
        for i in range(6):
            ds = rng.choice([c["boundDatasetIds"][0] for c in self.cards])
            self._add_card(ds, f"{self.ds_by_id[ds]['name']} - draft {i + 1}", "unknown", None, 3)

        self._assert_unique_inputs()
        executions = self._executions()
        activity = self._activity()
        triplets = self._triplets()

        snap = {
            "snapshot_id": f"snap_demo_s{self.seed}_{self.as_of:%Y%m%d}",
            "taken_at": self.as_of.isoformat(),
            "source": "demo",
            "instance": "northwind-demo",
            "counts": {"datasets": len(self.datasets), "dataflows": len(self.dataflows),
                       "cards": len(self.cards), "pages": len(self.pages),
                       "activity_events": len(activity), "triplets": len(triplets)},
            "datasets": self.datasets, "dataflows": self.dataflows,
            "cards": self.cards, "pages": self.pages,
            "activity": activity, "executions": executions,
            "triplets": triplets, "triplet_errors": {}, "errors": {},
        }
        return snap

    # -- integrity --------------------------------------------------------- #
    def _assert_unique_inputs(self) -> None:
        """Only the deliberate copies may share an input set (else dedup would
        report false duplicates)."""
        seen: Dict[frozenset, List[str]] = {}
        for df in self.dataflows:
            seen.setdefault(frozenset(df["inputDatasetIds"]), []).append(df["name"])
        for names in seen.values():
            if len(names) > 1:
                assert all(("copy" in n.lower()) for n in names[1:]), names

    # -- triplets ---------------------------------------------------------- #
    def _triplets(self) -> Dict[str, Any]:
        out = {}
        for df in self.dataflows:
            doc = self.flow_docs[df["id"]]
            out_ds = df["outputDatasetIds"][0]
            ds = self.ds_by_id[out_ds]
            schema = {"id": out_ds, "name": ds["name"], "rows": ds["rows"],
                      "columns": len(self.cols[out_ds]),
                      "schema": {"columns": [{"name": c, "type": t, "visible": True}
                                             for c, t in self.cols[out_ds]]}}
            bound = self.cards_by_ds.get(out_ds, [])
            if bound:
                c = bound[0]
                card = {"id": c["id"], "title": c["title"], "type": c["type"],
                        "datasources": [{"dataSourceId": out_ds, "dataSourceName": ds["name"]}],
                        "pageId": c["pageId"], "beastModes": c["_beastModes"],
                        "filters": c["_filters"],
                        "series": [{"column": "region", "aggregation": "GROUP"}]}
            else:
                card = {"id": f"{df['id']}-nocard", "title": f"{df['name']} (no card)", "type": "none",
                        "datasources": [{"dataSourceId": out_ds, "dataSourceName": ds["name"]}],
                        "pageId": "", "beastModes": [], "filters": [], "series": [],
                        "_note": "Output feeds other DataFlows only; no card binds it."}
            out[df["_triplet_lineage_id"]] = {"dataflow": doc, "schema": schema, "card": card}
        return out

    # -- run history ------------------------------------------------------- #
    def _executions(self) -> Dict[str, List[Dict[str, Any]]]:
        rng = self.rng
        out: Dict[str, List[Dict[str, Any]]] = {}
        flaky = {df["id"] for df in rng.sample(self.dataflows, 4)}
        for df in self.dataflows:
            cad = df["runCadence"]
            if cad == "hourly":
                starts = [i / 24 + rng.uniform(0, 0.01) for i in range(50)]
            elif cad == "4x/day":
                starts = [i / 4 + rng.uniform(0, 0.02) for i in range(50)]
            elif cad == "daily":
                starts = [i + 0.2 + rng.uniform(0, 0.05) for i in range(45)]
            elif cad == "weekly":
                starts = [i * 7 + rng.uniform(0, 1) for i in range(13)]
            elif cad == "on-submit":
                starts = sorted(rng.uniform(0, 90) for _ in range(rng.randint(8, 30)))
            else:  # manual — sporadic, often long ago
                base = rng.uniform(5, 220)
                starts = [base + rng.uniform(0, 40) for _ in range(rng.randint(1, 4))]
            rows = self.ds_by_id[df["outputDatasetIds"][0]]["rows"]
            runs = []
            for k, d in enumerate(sorted(starts)):
                failed = (df["id"] in flaky and k < 2) or rng.random() < 0.025
                dur = rng.uniform(40, 900) * (1 + df["actionCount"] / 10)
                runs.append({
                    "startTime": self._ts(d),
                    "endTime": self._ts(max(d - dur / 86400, 0)),
                    "status": "FAILED" if failed else "SUCCESS",
                    "triggeredBy": {"manual": "MANUAL", "on-submit": "FORM_SUBMIT"}.get(
                        cad, "DATASET_UPDATE" if rng.random() < 0.3 else "SCHEDULE"),
                    "rowsProcessed": 0 if failed else int(rows * rng.uniform(0.95, 1.05)),
                })
            out[df["id"]] = runs[:50]
        return out

    # -- 90 days of usage -------------------------------------------------- #
    def _activity(self) -> List[Dict[str, Any]]:
        rng = self.rng
        dormant = {p["id"] for p in self.pages
                   if p["name"].startswith(("Q3 2024", "Sandbox", "Copy of"))}
        live_pages = [p for p in self.pages if p["id"] not in dormant]
        weights = []
        for p in live_pages:
            if p["name"].startswith(("Executive", "Board", "Regional")):
                w = 9
            elif any(p["name"] == d["pages"][0] for d in DOMAINS):
                w = 6
            else:
                w = rng.choice([0.4, 1, 2, 3])
            weights.append(w)
        cards_by_id = {c["id"]: c for c in self.cards}
        events: List[Dict[str, Any]] = []
        users = list(self.users)
        # Heavy-tailed engagement: a few power users, a long tail of occasional ones.
        levels = [max(0.02, (rng.paretovariate(1.6) - 0.95) * 0.45) for _ in users]
        for day in range(90):
            dt = self.as_of - datetime.timedelta(days=day)
            weekday = dt.weekday() < 5
            for u, lvl in zip(users, levels):
                sessions = int(lvl * (1.0 if weekday else 0.15) + rng.random())
                for _ in range(min(sessions, 3)):
                    p = rng.choices(live_pages, weights=weights)[0]
                    t = day + rng.uniform(0, 0.7)
                    actor = {"id": u["id"], "name": u["name"]}
                    events.append({"timestamp": self._ts(t), "eventType": "PAGE_VIEW",
                                   "objectType": "page", "objectId": p["id"], "actor": actor})
                    for cid in rng.sample(p["cardIds"], min(len(p["cardIds"]), rng.randint(1, 3))):
                        events.append({"timestamp": self._ts(t - 0.001), "eventType": "CARD_VIEW",
                                       "objectType": "card", "objectId": cid, "actor": actor})
                        if rng.random() < 0.06:
                            ds = cards_by_id[cid]["boundDatasetIds"][0]
                            events.append({"timestamp": self._ts(t - 0.002), "eventType": "DATASET_VIEW",
                                           "objectType": "dataset", "objectId": ds, "actor": actor})
        events.sort(key=lambda e: e["timestamp"], reverse=True)
        return events
