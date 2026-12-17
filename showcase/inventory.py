import time

time.time()


class Item:
    def __init__(self, sku, qty, price):
        self.sku = sku
        self.qty = qty
        self.price = price

    def __str__(self):
        return f'{self.sku}x{self.qty}'

    def __float__(self):
        return self.qty * self.price


class OutOfStock(Exception):
    pass


class Transaction:
    # Changes made inside the block are undone if it fails.
    def __init__(self, stock):
        self.stock = stock
        self.undo = []

    def __enter__(self):
        return self

    def take(self, sku, qty):
        item = self.stock[sku]
        if item.qty < qty:
            raise OutOfStock(sku)
        self.undo.append((item, item.qty))
        item.qty -= qty

    def __exit__(self, kind, value, tb):
        if kind is None:
            return False
        for item, qty in reversed(self.undo):
            item.qty = qty
        return kind is OutOfStock


def make_stock(skus):
    stock = {}
    for i in range(skus):
        sku = f'S{i:03d}'
        stock[sku] = Item(sku, 50 + i % 30, 1.0 + (i % 17) * 0.25)
    return stock


def restock(stock):
    for item in stock.values():
        if item.qty < 30:
            item.qty += 50


def report(stock):
    lines = [f'{item}:{float(item):.2f}' for item in stock.values() if item.qty < 30]
    return len(', '.join(lines))


def run(skus, orders, days):
    stock = make_stock(skus)
    names = list(stock)
    seed = 1
    failed = 0
    check = 0
    for day in range(days):
        for o in range(orders):
            with Transaction(stock) as t:
                for line in range(3):
                    seed = (seed * 75 + 74) % 65537
                    t.take(names[seed % skus], 1 + seed % 7)
                continue
            failed += 1
        check += report(stock)
        restock(stock)
    value = sum(float(item) for item in stock.values())
    return failed, check, value


if __name__ == "__main__":
    t1 = time.time()
    failed, check, value = run(200, 600, 3000)
    print('failed %d check %d value %.2f' % (failed, check, value))
    print(time.time() - t1)
