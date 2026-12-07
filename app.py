import math
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Store Shelf Allocation", layout="centered")

SHEET_ID = "1TguuCjmf7ApIqMRtmSjUMtz4nY1akxIndxlENwFyQrc"
GSHEET_XLSX_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=xlsx"

# Category rules matching your Excel model
CATEGORY_CONFIG = {
    "Noodles": {
        "suffix": "ND",
        "sku_match": ["noodles", "nd"],
        "default_sos": 0.45,
        "max_vertical_stack": 2,
    },
    "Biscuit": {
        "suffix": "BI",
        "sku_match": ["biscuit", "biscuits", "bi"],
        "default_sos": 0.30,
        "max_vertical_stack": 2,
    },
    "Bingo": {
        "suffix": "SX",
        "sku_match": ["bingo", "bingo!", "sx"],
        "default_sos": 0.40,
        "max_vertical_stack": 2,
    },
}


def get_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    col_lookup = {str(c).strip().lower(): str(c).strip() for c in df.columns}
    for cand in candidates:
        if cand in df.columns:
            return cand
        low = cand.strip().lower()
        if low in col_lookup:
            return col_lookup[low]
    return None


def parse_sos_target(raw_val, fallback: float) -> float:
    if raw_val is None or (isinstance(raw_val, float) and math.isnan(raw_val)):
        return fallback
    s = str(raw_val).strip().replace("%", "")
    val = pd.to_numeric(s, errors="coerce")
    if pd.isna(val) or float(val) <= 0:
        return fallback
    num = float(val)
    return num / 100.0 if num > 1.0 else num


@st.cache_data(ttl=15, show_spinner="Loading latest allocations...")
def load_masters(url: str):
    sheets = pd.read_excel(url, sheet_name=None)
    cust_df = sheets["Customer Master"].dropna(how="all").copy()
    sku_df = sheets["SKU Master"].dropna(how="all").copy()

    cust_df.columns = [str(c).strip() for c in cust_df.columns]
    sku_df.columns = [str(c).strip() for c in sku_df.columns]
    return cust_df, sku_df


def calculate_outlet_requirements(
    skus: pd.DataFrame,
    shelf_rows: float,
    shelf_length_cm: float,
    shelf_height_cm: float,
    target_sos: float,
    max_vertical_stack: int,
) -> pd.DataFrame:
    total_frontage = float(shelf_rows) * float(shelf_length_cm)
    target_cap = total_frontage * float(target_sos)

    col_msku = get_col(skus, ["MSKU Code", "DS SKU"])
    col_len = get_col(skus, ["length", "Length"])
    col_ht = get_col(skus, ["Height", "height"])
    col_facing = get_col(skus, ["Facing", "facing"])
    col_depth = get_col(skus, ["Depth", "depth"])

    rows_data = []
    for _, row in skus.iterrows():
        msku = str(row.get(col_msku, "")).strip() if col_msku else ""
        sku_len = float(pd.to_numeric(row.get(col_len, 0), errors="coerce") or 0) if col_len else 0.0
        sku_ht = float(pd.to_numeric(row.get(col_ht, 0), errors="coerce") or 0) if col_ht else 0.0
        curr_facing = int(pd.to_numeric(row.get(col_facing, 0), errors="coerce") or 0) if col_facing else 0

        depth_raw = pd.to_numeric(row.get(col_depth, 1), errors="coerce") if col_depth else 1
        depth_val = 1 if (pd.isna(depth_raw) or int(depth_raw) <= 0) else int(depth_raw)

        if sku_ht > 0 and shelf_height_cm >= sku_ht and max_vertical_stack > 0:
            allowed_stack = min(int(max_vertical_stack), math.floor(shelf_height_cm / sku_ht))
        else:
            allowed_stack = 0

        pieces_per_facing = allowed_stack * depth_val

        rows_data.append({
            "MSKU Code": msku,
            "_len": sku_len,
            "_facing": curr_facing,
            "_stack": allowed_stack,
            "Pieces per Facing": pieces_per_facing,
            "_min_frontage": 0.0,
            "_rounds_added": 0,
        })

    df = pd.DataFrame(rows_data)
    if df.empty or total_frontage <= 0:
        return pd.DataFrame(columns=["MSKU Code", "Required Front Facings", "Pieces per Facing", "Required MSU Pieces"])

    # 1. First-Come-First-Serve Minimum Frontage within Target SOS cap
    cum_min = 0.0
    for idx, r in df.iterrows():
        if r["_facing"] > 0 and r["_len"] > 0 and r["_stack"] > 0:
            needed = r["_facing"] * r["_len"]
            if cum_min + needed <= target_cap:
                df.at[idx, "_min_frontage"] = needed
                cum_min += needed

    # 2. Rounds 1 to 8 (+Current Facing per round while within Target SOS cap)
    cum_total = cum_min
    for _ in range(1, 9):
        for idx, r in df.iterrows():
            if r["_min_frontage"] > 0:
                add_f = r["_facing"] * r["_len"]
                if cum_total + add_f <= target_cap:
                    df.at[idx, "_rounds_added"] += r["_facing"]
                    cum_total += add_f

    df["Required Front Facings"] = df.apply(
        lambda r: 0 if r["_min_frontage"] == 0 else int(r["_facing"] + r["_rounds_added"]),
        axis=1,
    )
    df["Required MSU Pieces"] = df["Required Front Facings"] * df["Pieces per Facing"]

    # Keep only SKUs that received allocation, matching the salesman view
    out = df[df["Required Front Facings"] > 0][
        ["MSKU Code", "Required Front Facings", "Pieces per Facing", "Required MSU Pieces"]
    ].reset_index(drop=True)

    return out


# --- Salesman UI ---
st.write("Select your route and outlet to view SKU allocations.")

try:
    customer_df, sku_df = load_masters(GSHEET_XLSX_URL)
except Exception as e:
    st.error(f"Could not sync with Google Sheet: {e}")
    st.stop()

col_ds = get_col(customer_df, ["DS"])
col_beat = get_col(customer_df, ["Beat"])
col_outlet = get_col(customer_df, ["Customer Name"])

# Stacked dropdowns (exact order from your screenshot)
ds_options = sorted(customer_df[col_ds].dropna().astype(str).str.strip().unique().tolist())
selected_ds = st.selectbox("Select DS Name", ds_options)

df_ds = customer_df[customer_df[col_ds].astype(str).str.strip() == selected_ds]
beat_options = sorted(df_ds[col_beat].dropna().astype(str).str.strip().unique().tolist())
selected_beat = st.selectbox("Select Beat", beat_options)

df_beat = df_ds[df_ds[col_beat].astype(str).str.strip() == selected_beat]
outlet_options = sorted(df_beat[col_outlet].dropna().astype(str).str.strip().unique().tolist())
selected_outlet = st.selectbox("Select Outlet Name", outlet_options)

selected_category = st.selectbox("Select Category", list(CATEGORY_CONFIG.keys()))

outlet_row = df_beat[df_beat[col_outlet].astype(str).str.strip() == selected_outlet].iloc[0]
cfg = CATEGORY_CONFIG[selected_category]
sfx = cfg["suffix"]

if sfx == "ND":
    col_rows = get_col(customer_df, ["No. of shelf"])
    col_len = get_col(customer_df, ["Length"])
    col_ht = get_col(customer_df, ["Height between rows", "Height.1", "Height"])
    col_sos = get_col(customer_df, ["SOS ND %"])
elif sfx == "BI":
    col_rows = get_col(customer_df, ["No. of shelf BI"])
    col_len = get_col(customer_df, ["Length BI"])
    col_ht = get_col(customer_df, ["Height between rows BI", "Height BI.1", "Height BI"])
    col_sos = get_col(customer_df, ["SOS Bisucit %", "SOS Biscuit %"])
else:
    col_rows = get_col(customer_df, ["No. of shelf SX"])
    col_len = get_col(customer_df, ["Length SX"])
    col_ht = get_col(customer_df, ["Height between rows SX", "Height SX.1", "Height SX"])
    col_sos = get_col(customer_df, ["SX SOS %", "SOS SX %"])

shelf_rows = float(pd.to_numeric(outlet_row.get(col_rows, 0), errors="coerce") or 0) if col_rows else 0.0
shelf_length = float(pd.to_numeric(outlet_row.get(col_len, 0), errors="coerce") or 0) if col_len else 0.0
shelf_height = float(pd.to_numeric(outlet_row.get(col_ht, 0), errors="coerce") or 0) if col_ht else 0.0
target_sos = parse_sos_target(outlet_row.get(col_sos, None) if col_sos else None, fallback=cfg["default_sos"])

col_sku_cat = get_col(sku_df, ["Category"])
match_set = {m.lower() for m in cfg["sku_match"]}
cat_skus = sku_df[sku_df[col_sku_cat].astype(str).str.strip().str.lower().isin(match_set)].copy()

result_table = calculate_outlet_requirements(
    skus=cat_skus,
    shelf_rows=shelf_rows,
    shelf_length_cm=shelf_length,
    shelf_height_cm=shelf_height,
    target_sos=target_sos,
    max_vertical_stack=cfg["max_vertical_stack"],
)

st.subheader(f"Requirements for: {selected_outlet}")

if result_table.empty:
    st.info(f"No SKU requirements allocated for {selected_outlet} in {selected_category}.")
else:
    st.dataframe(result_table, use_container_width=True, hide_index=True)