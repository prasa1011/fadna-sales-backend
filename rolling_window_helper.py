"""FADNA rolling two-calendar-month date boundaries, Sri Lanka time."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def rolling_window(today=None):
    today = today or datetime.now(ZoneInfo('Asia/Colombo')).date()
    current_start = today.replace(day=1)
    previous_start = (current_start - timedelta(days=1)).replace(day=1)
    if current_start.month == 12:
        next_start = date(current_start.year + 1, 1, 1)
    else:
        next_start = date(current_start.year, current_start.month + 1, 1)
    return previous_start, next_start


if __name__ == '__main__':
    start, end = rolling_window()
    print('Start inclusive:', start)
    print('End exclusive:', end)
