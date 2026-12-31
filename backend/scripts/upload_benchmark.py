"""Compare the compatibility DataFrame path with upload admission. No network or DB."""
import gc
from statistics import median
from time import perf_counter
import tracemalloc

from services.uploads import prepare
from utils.file_utils import read_upload_file
from utils.email_utils import unique_upload_emails, detect_email_column


def dataframe(content, name):
    frame = read_upload_file(content, name)
    return unique_upload_emails(frame, detect_email_column(frame))


def benchmark():
    for size in (10000, 50000, 100000):
        raw = b"Email,name,code\n" + b"".join(
            f"user{i}@example.org,Example,{i}\n".encode() for i in range(size))
        assert dataframe(raw, "example.csv") == prepare(raw, "example.csv")
        for parse in (dataframe, prepare):
            samples = []
            for _ in range(3):
                gc.collect()
                start = perf_counter()
                parse(raw, "example.csv")
                samples.append(perf_counter() - start)
            gc.collect()
            tracemalloc.start()
            parse(raw, "example.csv")
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            print(size, parse.__name__, f"{median(samples)*1000:.2f} ms", peak, "bytes")


if __name__ == "__main__":
    benchmark()
