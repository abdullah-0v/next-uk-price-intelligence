from pathlib import Path
from typing import Any
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet


def export_all_reports(df: pd.DataFrame, output_dir: Path, date_str: str, scraped_at: str) -> dict[str, Path]:
    import re
    output_dir.mkdir(parents=True, exist_ok=True)
    df = df.apply(lambda c: c.map(lambda v: re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', v) if isinstance(v, str) else v) if c.dtype == 'object' else c)
    daily_dir = output_dir / "daily_snapshots"
    daily_dir.mkdir(parents=True, exist_ok=True)

    daily_csv = daily_dir / f"next_{date_str}.csv"
    latest_csv = output_dir / "latest_catalog.csv"
    alerts_csv = output_dir / "price_alerts.csv"
    excel_path = output_dir / "Next_Executive_Report.xlsx"

    df.to_csv(daily_csv, index=False, encoding="utf-8-sig")
    df.to_csv(latest_csv, index=False, encoding="utf-8-sig")

    alerts_df = df[df["status"].isin(["Price Drop", "Price Increase", "New Arrival"])].copy()
    alerts_df.sort_values(by=["price_change_pct", "discount_vs_was_pct"], ascending=[True, False], inplace=True)
    alerts_df.to_csv(alerts_csv, index=False, encoding="utf-8-sig")

    _build_excel_workbook(df, alerts_df, excel_path, scraped_at)

    return {
        "daily_csv": daily_csv,
        "latest_csv": latest_csv,
        "alerts_csv": alerts_csv,
        "excel": excel_path,
    }


def _build_excel_workbook(df: pd.DataFrame, alerts_df: pd.DataFrame, excel_path: Path, scraped_at: str) -> None:
    wb = Workbook()

    # Palette
    navy_fill = PatternFill(start_color="0F2942", end_color="0F2942", fill_type="solid")
    slate_header = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    card_bg = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    drop_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    rise_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    new_fill = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")

    # Fonts
    banner_font = Font(name="Calibri", color="FFFFFF", bold=True, size=15)
    sub_banner_font = Font(name="Calibri", color="CBD5E1", italic=True, size=10)
    sec_hdr_font = Font(name="Calibri", color="FFFFFF", bold=True, size=11)
    kpi_label_font = Font(name="Calibri", color="334155", bold=True, size=10)
    kpi_val_font = Font(name="Calibri", color="0F172A", bold=True, size=12)
    body_font = Font(name="Calibri", color="1E293B", size=10)

    drop_font = Font(name="Calibri", color="166534", bold=True, size=10)
    rise_font = Font(name="Calibri", color="991B1B", bold=True, size=10)
    new_font = Font(name="Calibri", color="075985", bold=True, size=10)

    # Borders
    thin_gray = Side(style="thin", color="CBD5E1")
    med_navy = Side(style="medium", color="0F2942")
    card_border = Border(left=thin_gray, right=thin_gray, top=thin_gray, bottom=thin_gray)
    header_border = Border(left=thin_gray, right=thin_gray, top=med_navy, bottom=med_navy)

    # ---------------------------------------------------------
    # TAB 1: EXECUTIVE SUMMARY DASHBOARD
    # ---------------------------------------------------------
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Executive Summary"

    ws_sum.merge_cells("A1:G1")
    ws_sum["A1"] = "NEXT UK COMPETITOR PRICE INTELLIGENCE DASHBOARD"
    ws_sum["A1"].font = banner_font
    ws_sum["A1"].fill = navy_fill
    ws_sum["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_sum.row_dimensions[1].height = 34

    ws_sum.merge_cells("A2:G2")
    ws_sum["A2"] = f"Automated Catalog Snapshot & Historical Price Diff  |  Generated (UTC): {scraped_at}"
    ws_sum["A2"].font = sub_banner_font
    ws_sum["A2"].fill = navy_fill
    ws_sum["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_sum.row_dimensions[2].height = 20

    valid_prices = df["effective_price_gbp"].dropna()
    drops_count = int((df["status"] == "Price Drop").sum())
    increases_count = int((df["status"] == "Price Increase").sum())
    new_count = int((df["status"] == "New Arrival").sum())
    avg_price = round(float(valid_prices.mean()), 2) if not valid_prices.empty else 0.0
    max_disc = round(float(df["discount_vs_was_pct"].max()), 1) if not df.empty else 0.0

    kpis: list[tuple[str, Any]] = [
        ("Total Unique SKUs Tracked", f"{len(df):,}"),
        ("Price Drops Detected", f"{drops_count:,}"),
        ("Price Increases Detected", f"{increases_count:,}"),
        ("New Arrivals Flagged", f"{new_count:,}"),
        ("Average Catalog Price (£)", f"£{avg_price:,.2f}"),
        ("Highest Markdown Discount", f"{max_disc}%"),
    ]

    ws_sum.row_dimensions[4].height = 24
    ws_sum["A4"] = "KEY PERFORMANCE METRICS"
    ws_sum["B4"] = "VALUE"
    for col in ("A4", "B4"):
        ws_sum[col].font = sec_hdr_font
        ws_sum[col].fill = slate_header
        ws_sum[col].border = header_border
        ws_sum[col].alignment = Alignment(horizontal="left" if col == "A4" else "right", vertical="center", indent=1)

    for idx, (label, val) in enumerate(kpis, start=5):
        ws_sum.row_dimensions[idx].height = 22
        c_lbl = ws_sum[f"A{idx}"]
        c_val = ws_sum[f"B{idx}"]
        c_lbl.value = label
        c_lbl.font = kpi_label_font
        c_lbl.fill = card_bg
        c_lbl.border = card_border
        c_lbl.alignment = Alignment(horizontal="left", vertical="center", indent=1)

        c_val.value = val
        c_val.font = kpi_val_font
        c_val.fill = card_bg
        c_val.border = card_border
        c_val.alignment = Alignment(horizontal="right", vertical="center")

    # Department Breakdown Table (Columns D:F)
    ws_sum["D4"] = "DEPARTMENT"
    ws_sum["E4"] = "SKU COUNT"
    ws_sum["F4"] = "AVG PRICE (£)"
    for col in ("D4", "E4", "F4"):
        ws_sum[col].font = sec_hdr_font
        ws_sum[col].fill = slate_header
        ws_sum[col].border = header_border
        ws_sum[col].alignment = Alignment(horizontal="left" if col == "D4" else "right", vertical="center")

    dept_grp = (
        df.groupby("department", dropna=False)
        .agg(sku_count=("sku_key", "count"), avg_price=("effective_price_gbp", "mean"))
        .reset_index()
        .sort_values(by="sku_count", ascending=False)
    )
    dept_records: list[dict[str, Any]] = dept_grp.to_dict("records")  # type: ignore[assignment]
    for idx, r in enumerate(dept_records, start=5):
        ws_sum.row_dimensions[idx].height = 21
        dept_val = str(r["department"]) if pd.notna(r["department"]) else "General"
        sku_cnt = int(float(str(r["sku_count"])))
        avg_p = round(float(str(r["avg_price"])), 2) if pd.notna(r["avg_price"]) else 0.0

        row_bg = zebra_fill if idx % 2 == 0 else PatternFill(fill_type=None)
        for col_let, val, num_fmt, align in (
            ("D", dept_val, None, "left"),
            ("E", sku_cnt, "#,##0", "right"),
            ("F", avg_p, "£#,##0.00", "right"),
        ):
            cell = ws_sum[f"{col_let}{idx}"]
            cell.value = val
            cell.font = body_font
            cell.border = card_border
            if row_bg.fill_type:
                cell.fill = row_bg
            if num_fmt:
                cell.number_format = num_fmt
            cell.alignment = Alignment(horizontal=align, vertical="center")

    # Top Brands Table (Columns A:C)
    brand_start = max(13, 5 + len(dept_records) + 2)
    ws_sum.row_dimensions[brand_start].height = 24
    ws_sum[f"A{brand_start}"] = "TOP BRANDS TRACKED"
    ws_sum[f"B{brand_start}"] = "SKUS"
    ws_sum[f"C{brand_start}"] = "AVG PRICE (£)"
    for col in (f"A{brand_start}", f"B{brand_start}", f"C{brand_start}"):
        ws_sum[col].font = sec_hdr_font
        ws_sum[col].fill = slate_header
        ws_sum[col].border = header_border
        ws_sum[col].alignment = Alignment(horizontal="left" if col.startswith("A") else "right", vertical="center")

    brand_grp = (
        df.groupby("brand", dropna=False)
        .agg(cnt=("sku_key", "count"), avg_p=("effective_price_gbp", "mean"))
        .reset_index()
        .sort_values(by="cnt", ascending=False)
        .head(12)
    )
    brand_records: list[dict[str, Any]] = brand_grp.to_dict("records")  # type: ignore[assignment]
    for idx, r in enumerate(brand_records, start=brand_start + 1):
        ws_sum.row_dimensions[idx].height = 20
        brand_val = str(r["brand"]) if pd.notna(r["brand"]) else "Next"
        cnt_val = int(float(str(r["cnt"])))
        avg_p = round(float(str(r["avg_p"])), 2) if pd.notna(r["avg_p"]) else 0.0

        for col_let, val, num_fmt, align in (
            ("A", brand_val, None, "left"),
            ("B", cnt_val, "#,##0", "right"),
            ("C", avg_p, "£#,##0.00", "right"),
        ):
            cell = ws_sum[f"{col_let}{idx}"]
            cell.value = val
            cell.font = body_font
            cell.border = card_border
            if idx % 2 == 0:
                cell.fill = zebra_fill
            if num_fmt:
                cell.number_format = num_fmt
            cell.alignment = Alignment(horizontal=align, vertical="center")

    # Top Markdowns / Latest Movers Preview (Columns D:G alongside Top Brands)
    ws_sum[f"D{brand_start}"] = "HIGHLIGHTED ITEMS (TOP MARKDOWNS / MOVERS)"
    ws_sum[f"E{brand_start}"] = "BRAND"
    ws_sum[f"F{brand_start}"] = "PRICE (£)"
    ws_sum[f"G{brand_start}"] = "DISCOUNT"
    for col in (f"D{brand_start}", f"E{brand_start}", f"F{brand_start}", f"G{brand_start}"):
        ws_sum[col].font = sec_hdr_font
        ws_sum[col].fill = slate_header
        ws_sum[col].border = header_border
        ws_sum[col].alignment = Alignment(horizontal="left" if col[0] in ("D", "E") else "right", vertical="center")

    preview_df = df.dropna(subset=["effective_price_gbp"]).sort_values(
        by=["discount_vs_was_pct", "effective_price_gbp"], ascending=[False, False]
    ).head(12)
    preview_rows: list[dict[str, Any]] = preview_df[["title", "brand", "effective_price_gbp", "discount_vs_was_pct"]].to_dict("records")  # type: ignore[assignment]
    for idx, r in enumerate(preview_rows, start=brand_start + 1):
        title_txt = str(r["title"])[:44]
        brand_txt = str(r["brand"])
        price_num = float(str(r["effective_price_gbp"]))
        disc_num = float(str(r["discount_vs_was_pct"]))

        for col_let, val, num_fmt, align in (
            ("D", title_txt, None, "left"),
            ("E", brand_txt, None, "left"),
            ("F", price_num, "£#,##0.00", "right"),
            ("G", disc_num, '0.0"%"', "right"),
        ):
            cell = ws_sum[f"{col_let}{idx}"]
            cell.value = val
            cell.font = drop_font if (col_let == "G" and disc_num > 0) else body_font
            cell.border = card_border
            if disc_num > 0:
                cell.fill = drop_fill
            elif idx % 2 == 0:
                cell.fill = zebra_fill
            if num_fmt:
                cell.number_format = num_fmt
            cell.alignment = Alignment(horizontal=align, vertical="center")

    col_widths = {1: 30, 2: 16, 3: 4, 4: 42, 5: 16, 6: 16, 7: 14}
    for col_idx, width in col_widths.items():
        ws_sum.column_dimensions[get_column_letter(col_idx)].width = width

    # ---------------------------------------------------------
    # TAB 2: PRICE ALERTS
    # ---------------------------------------------------------
    ws_alerts = wb.create_sheet(title="Price Alerts")
    _write_df_to_sheet(
        ws_alerts, alerts_df.head(50000), navy_fill, sec_hdr_font, body_font,
        zebra_fill, drop_fill, drop_font, rise_fill, rise_font, new_fill, new_font, card_border, header_border
    )

    # ---------------------------------------------------------
    # TAB 3: FULL CATALOG
    # ---------------------------------------------------------
    ws_cat = wb.create_sheet(title="Full Catalog")
    _write_df_to_sheet(
        ws_cat, df.head(100000), navy_fill, sec_hdr_font, body_font,
        zebra_fill, drop_fill, drop_font, rise_fill, rise_font, new_fill, new_font, card_border, header_border
    )

    wb.save(excel_path)


def _write_df_to_sheet(
    ws: Worksheet,
    frame: pd.DataFrame,
    header_fill: PatternFill,
    header_font: Font,
    body_font: Font,
    zebra_fill: PatternFill,
    drop_fill: PatternFill,
    drop_font: Font,
    rise_fill: PatternFill,
    rise_font: Font,
    new_fill: PatternFill,
    new_font: Font,
    cell_border: Border,
    header_border: Border,
) -> None:
    if frame.empty:
        ws["A1"] = "No price alerts recorded on this run."
        ws["A1"].font = body_font
        return

    cols = list(frame.columns)
    ws.append(cols)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{len(frame) + 1}"
    ws.row_dimensions[1].height = 25

    for c_idx in range(1, len(cols) + 1):
        cell = ws.cell(row=1, column=c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = header_border
        cell.alignment = Alignment(horizontal="center", vertical="center")

    status_col_idx = cols.index("status") + 1 if "status" in cols else None
    gbp_cols = {i + 1 for i, c in enumerate(cols) if c.endswith("_gbp")}
    pct_cols = {i + 1 for i, c in enumerate(cols) if c.endswith("_pct")}

    for r_idx, row in enumerate(frame.itertuples(index=False, name=None), start=2):
        clean_row: list[Any] = [None if pd.isna(v) else v for v in row]
        ws.append(clean_row)
        ws.row_dimensions[r_idx].height = 20

        status_val = clean_row[status_col_idx - 1] if status_col_idx else ""
        row_fill = None
        row_font = body_font
        if status_val == "Price Drop":
            row_fill = drop_fill
            row_font = drop_font
        elif status_val == "Price Increase":
            row_fill = rise_fill
            row_font = rise_font
        elif status_val == "New Arrival":
            row_fill = new_fill
            row_font = new_font
        elif r_idx % 2 == 0:
            row_fill = zebra_fill

        for c_idx in range(1, len(cols) + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.border = cell_border
            cell.font = row_font if c_idx == status_col_idx else body_font
            if row_fill:
                cell.fill = row_fill
            if c_idx in gbp_cols and isinstance(cell.value, (int, float)):
                cell.number_format = "£#,##0.00"
            elif c_idx in pct_cols and isinstance(cell.value, (int, float)):
                cell.number_format = '0.0"%"'

    for c_idx, col_name in enumerate(cols, start=1):
        width = 40 if col_name in ("title", "url") else 18
        ws.column_dimensions[get_column_letter(c_idx)].width = width