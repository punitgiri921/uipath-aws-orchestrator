"""Fargate job: draw a bar chart of sales by product."""

import io
import os
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")  # draw to a file, since a container has no screen
import matplotlib.pyplot as plt
from openpyxl import load_workbook


def sales_by_product(source):
    """Return (product, total value) pairs, biggest first."""
    rows = load_workbook(io.BytesIO(source), read_only=True).active.iter_rows(
        values_only=True
    )
    header = next(rows)
    product, value = header.index("Product"), header.index("Value")

    totals = defaultdict(float)
    for row in rows:
        totals[row[product]] += row[value]
    return sorted(totals.items(), key=lambda pair: pair[1], reverse=True)


def draw_chart(sales):
    """Return the chart as PNG bytes."""
    figure, axes = plt.subplots(figsize=(9, 5))
    bars = axes.bar([name for name, _ in sales], [total for _, total in sales], color="#2F6DB5")
    axes.bar_label(bars, fmt="${:,.0f}", padding=3)
    axes.set_title("Sales by product")
    axes.set_ylabel("Total order value ($)")
    axes.margins(y=0.12)
    axes.spines[["top", "right"]].set_visible(False)
    figure.tight_layout()

    result = io.BytesIO()
    figure.savefig(result, format="png", dpi=150)
    plt.close(figure)
    return result.getvalue()


def main():
    import boto3

    s3 = boto3.client("s3")
    bucket = os.environ["DATA_BUCKET"]
    source = s3.get_object(Bucket=bucket, Key=os.environ["INPUT_KEY"])["Body"].read()
    s3.put_object(
        Bucket=bucket,
        Key=f"outputs/{os.environ['JOB_ID']}/sales-by-product.png",
        Body=draw_chart(sales_by_product(source)),
        ContentType="image/png",
    )


if __name__ == "__main__":
    main()
