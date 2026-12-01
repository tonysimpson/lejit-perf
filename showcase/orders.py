import time

time.time()


class Order:
    def __init__(self, region, qty, price):
        self.region = region
        self.qty = qty
        self.price = price

    def total(self):
        return self.qty * self.price


class Line:
    def __init__(self, region, qty, amount):
        self.region = region
        self.qty = qty
        self.amount = amount


def discount(order):
    if order.qty >= 10:
        return 0.9
    return 1.0


def priced_lines(n, seed):
    # A fixed pseudo-random order book, so every run gives the same answer.
    for i in range(n):
        seed = (seed * 75 + 74) % 65537
        region = seed % 8
        seed = (seed * 75 + 74) % 65537
        qty = 1 + seed % 20
        seed = (seed * 75 + 74) % 65537
        price = (seed % 10000) / 100.0
        order = Order(region, qty, price)
        amount = order.total() * discount(order)
        if amount > 50.0:
            yield Line(order.region, order.qty, amount)


def summarise(lines):
    totals = [0.0] * 8
    units = 0
    best = lines[0]
    for line in lines:
        totals[line.region] += line.amount
        units += line.qty
        if line.amount > best.amount:
            best = line
    return sum(totals), units, best.amount


def run(n, days):
    revenue = 0.0
    units = 0
    best = 0.0
    for day in range(days):
        lines = []
        for line in priced_lines(n, day + 1):
            lines.append(line)
        day_revenue, day_units, day_best = summarise(lines)
        revenue += day_revenue
        units += day_units
        if day_best > best:
            best = day_best
    return revenue, units, best


if __name__ == "__main__":
    t1 = time.time()
    revenue, units, best = run(20000, 200)
    print('revenue %.2f units %d best %.2f' % (revenue, units, best))
    print(time.time() - t1)
