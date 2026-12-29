"""EC2 job: add a pivot-style summary sheet to the orders workbook.

Usage: python pivot_summary.py <orders.xlsx> <result.xlsx>
The SSM document in the CDK stack copies both files from and to S3.
"""

import sys

import pandas as pd

STATUSES = ["purchased", "shipped", "delivered"]


def summarise(orders):
    """Total value per product (rows) and status (columns), with totals."""
    summary = orders.pivot_table(
        index="Product",
        columns="Status",
        values="Value",
        aggfunc="sum",
        fill_value=0,
        margins=True,
        margins_name="Total",
    )
    return summary.reindex(columns=[*STATUSES, "Total"], fill_value=0)


def main(source, target):
    orders = pd.read_excel(source)
    summary = summarise(orders)
    with pd.ExcelWriter(target, engine="openpyxl") as writer:
        summary.to_excel(writer, sheet_name="Summary")
        orders.to_excel(writer, sheet_name="Orders", index=False)

        sheet = writer.sheets["Summary"]
        sheet.column_dimensions["A"].width = 18
        for row in sheet.iter_rows(min_row=2, min_col=2):
            for cell in row:
                cell.number_format = "$#,##0.00"
        for letter in "BCDE":
            sheet.column_dimensions[letter].width = 14


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
