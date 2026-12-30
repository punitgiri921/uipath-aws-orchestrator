"""format-table-zip: turn the plain orders sheet into a formatted table."""

import io
import os

import boto3
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

s3 = boto3.client("s3")

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
STATUS_FILLS = {
    "purchased": PatternFill("solid", fgColor="FFF2CC"),
    "shipped": PatternFill("solid", fgColor="DDEBF7"),
    "delivered": PatternFill("solid", fgColor="E2EFDA"),
}
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def format_orders(source):
    """Take the orders workbook as bytes and return the formatted one as bytes."""
    workbook = load_workbook(io.BytesIO(source))
    sheet = workbook.active

    columns = {cell.value: cell.column for cell in sheet[1]}
    status_column = columns["Status"]
    value_column = columns["Value"]

    for row in sheet.iter_rows():
        for cell in row:
            cell.border = BORDER

    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center")

    for row in range(2, sheet.max_row + 1):
        status = sheet.cell(row, status_column)
        if status.value in STATUS_FILLS:
            status.fill = STATUS_FILLS[status.value]
        sheet.cell(row, value_column).number_format = "$#,##0.00"

    for column in sheet.columns:
        longest = max(len(str(cell.value or "")) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = longest + 4

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    result = io.BytesIO()
    workbook.save(result)
    return result.getvalue()


def handler(job, context):
    bucket = os.environ["DATA_BUCKET"]
    key = job.get("input_key") or os.environ["INPUT_KEY"]
    source = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    s3.put_object(
        Bucket=bucket,
        Key=f"outputs/{job['job_id']}/orders-formatted.xlsx",
        Body=format_orders(source),
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
