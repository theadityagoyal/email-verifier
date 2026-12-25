import pandas as pd
import re


def detect_email_column(df: pd.DataFrame) -> str:
    """Prefer explicit email labels over generic mail labels and sampled data."""
    if df.empty:
        raise ValueError("DataFrame is empty")

    for pattern in (r"^email$", r"e[ _-]?mail", r"mail(?!ing)"):
        for col in df.columns:
            label = str(col).strip().lower()
            if "@" not in label and re.search(pattern, label):
                return col

    # Content fallback
    # Use a reasonable sample size to balance performance and accuracy
    SAMPLE_SIZE = min(10, len(df))
    for col in df.columns:
        # Take a small sample to avoid expensive ops on huge frames
        sample = df[col].dropna().astype(str).head(SAMPLE_SIZE)
        if sample.str.contains("@").sum() >= 1:
            if "@" in str(col):
                raise ValueError("Add an email header above the first address.")
            return col

    raise ValueError("No column resembling an e-mail address found.")


def unique_upload_emails(df: pd.DataFrame, email_col: str) -> tuple[list[str], int]:
    from validators.syntax_validator import canonical_email
    series = df[email_col].dropna().astype(str).str.strip().str.lower()
    addresses = series[series.str.contains("@")]
    unique = list(dict.fromkeys(map(canonical_email, addresses.unique())))
    return unique, len(addresses) - len(unique)
