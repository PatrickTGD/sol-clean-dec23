"""Clean hourly Solana paper bot (bars-replay/v1).

Reads hello, then batch messages (one bar each, with the account),
and replies to every batch with orders. Scoring is risk-aware
momentum: a symbol's 12-bar return divided by the typical size of
its hourly moves, so a steady climb outranks a jumpy one. The two
best positive scores are held near a quarter of equity each and the
book is rotated every 6 bars. Paper capital only.
"""

import json
import math
import sys

SPAN = 12
ROTATE = 6
PICKS = 2
TARGET_BPS = 2350  # leave headroom under the 2500 weight cap
SLIP_BPS = 300


class CleanBot:
    def __init__(self, hello):
        self.hello = hello
        self.info = {s["symbol"]: s for s in hello["symbols"]}
        self.series = {name: [] for name in self.info}
        self.warmup = hello.get("warmup_bars", 0)
        self.serial = 0

    def next_id(self):
        self.serial += 1
        return "c%d" % self.serial

    def score(self, name):
        prices = self.series[name]
        if len(prices) <= SPAN or prices[-1 - SPAN] == 0:
            return None
        moves = []
        for i in range(len(prices) - SPAN, len(prices)):
            if prices[i - 1] > 0:
                moves.append(abs(math.log(prices[i] / prices[i - 1])))
        wiggle = sum(moves) / len(moves) if moves else 0.0
        gain = prices[-1] / prices[-1 - SPAN] - 1.0
        return gain / (0.01 + wiggle)

    def held_value(self, name, qty):
        prices = self.series[name]
        if not prices or qty == 0:
            return 0
        meta = self.info[name]
        scale = self.hello["capital"]["quote_scale"]
        return (qty * prices[-1] * 10 ** scale
                // 10 ** (meta["qty_scale"] + meta["price_scale"]))

    def on_batch(self, batch):
        for bar in batch["bars"]:
            self.series[bar["symbol"]].append(int(bar["c"]))
        if batch["seq"] < self.warmup or batch["seq"] % ROTATE != 0:
            return []
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {p["symbol"]: int(p["qty"])
                     for p in account["positions"] if int(p["qty"]) > 0}
        table = []
        for name in self.info:
            value = self.score(name)
            if value is not None and value > 0:
                table.append((value, name))
        table.sort(reverse=True)
        picks = [name for _, name in table[:PICKS]]
        orders = []
        for name in sorted(positions):
            if name not in picks:
                orders.append({"side": "sell",
                               "client_id": self.next_id(),
                               "symbol": name,
                               "qty": str(positions[name]),
                               "max_slippage_bps": SLIP_BPS})
        minimum = int(self.hello["fees"]["min_notional_quote_units"])
        budget = cash * 98 // 100
        for name in picks:
            target = equity * TARGET_BPS // 10000
            want = min(target - self.held_value(name, positions.get(name, 0)),
                       budget)
            if want >= minimum:
                orders.append({"side": "buy",
                               "client_id": self.next_id(),
                               "symbol": name,
                               "notional_quote_units": str(want),
                               "max_slippage_bps": SLIP_BPS})
                budget -= want
        return orders[:self.hello["caps"]["max_orders_per_bar"]]


def main():
    bot = None
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        if message["type"] == "hello":
            bot = CleanBot(message)
        elif message["type"] == "batch" and bot is not None:
            answer = {"type": "reply", "seq": message["seq"],
                      "orders": bot.on_batch(message)}
            sys.stdout.write(json.dumps(answer) + "\n")
            sys.stdout.flush()
        elif message["type"] == "done":
            break


if __name__ == "__main__":
    main()
