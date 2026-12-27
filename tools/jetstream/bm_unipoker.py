"""
Poker hands scored with regular expressions over Unicode playing-card characters (U+1F0A1..):
2000 deals of five cards to four players, each hand sorted by rank, joined into a string and
matched against flush, straight and n-of-a-kind patterns to rank it, and the winners counted.

Python port of JetStream 3's UniPoker (workloads/RexBench/UniPoker), originally from RexBench
by Apple Inc.; licence in licenses/unipoker.txt. JS strings are UTF-16, so the original's match
lengths and string offsets count two per card; here they count one. Math.random is JetStream's
seeded one, reset before each iteration as JetStream does, so every iteration deals the same
hands.
"""

import re

import pyperf

M32 = 0xffffffff


class Random:
    """JetStream's deterministic Math.random (Robert Jenkins' 32 bit integer hash)"""
    INITIAL_SEED = 49734321

    def __init__(self):
        self.seed = self.INITIAL_SEED

    def reset(self):
        self.seed = self.INITIAL_SEED

    def random(self):
        seed = self.seed
        seed = ((seed + 0x7ed55d16) + (seed << 12)) & M32
        seed = ((seed ^ 0xc761c23c) ^ (seed >> 19)) & M32
        seed = ((seed + 0x165667b1) + (seed << 5)) & M32
        seed = ((seed + 0xd3a2646c) ^ (seed << 9)) & M32
        seed = ((seed + 0xfd7046c5) + (seed << 3)) & M32
        seed = ((seed ^ 0xb55a4f09) ^ (seed >> 16)) & M32
        self.seed = seed
        return seed / 4294967296.0


RNG = Random()


def card_rank(card):
    """a card's rank, aces high"""
    rank = ord(card[0]) & 0xf
    if rank == 0x1:  # make aces higher than kings
        rank = 0xf
    return rank


class CardDeck:
    # spades, hearts, clubs, diamonds; ace to king (no knights, 0xc)
    NEW_DECK = [chr(base + rank) for base in (0x1f0a0, 0x1f0b0, 0x1f0d0, 0x1f0c0)
                for rank in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14)]
    RANK_NAMES = ["", "Ace", "2", "3", "4", "5", "6", "7", "8", "9", "10", "Jack", "",
                  "Queen", "King"]

    def __init__(self):
        self.new_deck()

    def new_deck(self):
        self._cards = CardDeck.NEW_DECK[:]

    def shuffle(self):
        self.new_deck()
        cards = self._cards
        index = 52
        while index != 0:
            random_index = int(RNG.random() * index)
            index -= 1
            cards[index], cards[random_index] = cards[random_index], cards[index]

    def deal_one_card(self):
        return self._cards.pop(0)

    @staticmethod
    def card_name(card):
        if isinstance(card, str):
            card = ord(card[0])
        return CardDeck.RANK_NAMES[card & 0xf]


def _any_suit(rank):
    """a character class of the four cards of rank, in the original's suit order"""
    return '[' + ''.join(chr(base + rank) for base in (0x1f0a0, 0x1f0b0, 0x1f0d0, 0x1f0c0)) + ']'


# the original's patterns, built rather than written out (they are the same strings)
_HIGH_TO_LOW = (1, 14, 13, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2)
FLUSH_PATTERN = '|'.join('([%s-%s]{5})' % (chr(base + 1), chr(base + 14))
                         for base in (0x1f0a0, 0x1f0b0, 0x1f0c0, 0x1f0d0))
_runs = [''.join(_any_suit(r) for r in _HIGH_TO_LOW[i:i + 5]) for i in range(9)]
_runs[0] = '(' + _runs[0] + ')'  # group 1: ace high, a royal flush if it's a flush too
_runs.append(''.join(_any_suit(r) for r in (1, 5, 4, 3, 2)))
STRAIGHT_PATTERN = '|'.join(_runs)
OF_A_KIND_PATTERN = '|'.join('(?:%s{2,4})' % _any_suit(r) for r in _HIGH_TO_LOW)


class Hand:
    FLUSH_RE = re.compile(FLUSH_PATTERN)
    STRAIGHT_RE = re.compile(STRAIGHT_PATTERN)
    OF_A_KIND_RE = re.compile(OF_A_KIND_PATTERN)

    ROYAL_FLUSH = 0x900000
    STRAIGHT_FLUSH = 0x800000
    FOUR_OF_A_KIND = 0x700000
    FULL_HOUSE = 0x600000
    FLUSH = 0x500000
    STRAIGHT = 0x400000
    THREE_OF_A_KIND = 0x300000
    TWO_PAIR = 0x200000
    PAIR = 0x100000

    def __init__(self):
        self.clear()

    def clear(self):
        self._cards = []
        self._rank = 0

    def take_card(self, card):
        self._cards.append(card)

    def score(self):
        # highest rank to lowest (stable, as JS's sort)
        self._cards.sort(key=lambda card: -card_rank(card))
        cards = self._cards
        hand_string = ''.join(cards)

        flush_result = Hand.FLUSH_RE.search(hand_string)
        straight_result = Hand.STRAIGHT_RE.search(hand_string)
        of_a_kind_result = Hand.OF_A_KIND_RE.search(hand_string)

        if flush_result:
            if straight_result:
                if straight_result.group(1):
                    self._rank = Hand.ROYAL_FLUSH
                else:
                    self._rank = Hand.STRAIGHT_FLUSH
            else:
                self._rank = Hand.FLUSH
            self._rank |= card_rank(cards[0]) << 16 | card_rank(cards[1]) << 12
        elif straight_result:
            self._rank = Hand.STRAIGHT | card_rank(cards[0]) << 16 | card_rank(cards[1]) << 12
        elif of_a_kind_result:
            first = of_a_kind_result.group(0)
            if len(first) == 4:
                self._rank = Hand.FOUR_OF_A_KIND | card_rank(cards[0])
            else:
                # a pair or three of a kind: look for two pair or a full house
                remaining = hand_string.index(first) + len(first)
                second = None
                if remaining <= 3:
                    second = Hand.OF_A_KIND_RE.search(hand_string[remaining:])
                if second:
                    second = second.group(0)
                    if (len(first) == 3 and len(second) == 2) or (len(first) == 2 and len(second) == 3):
                        if len(first) == 3:
                            three_rank, two_rank = card_rank(first[0]), card_rank(second[0])
                        else:
                            three_rank, two_rank = card_rank(second[0]), card_rank(first[0])
                        # (three_rank < 12) is the original's typo for << 12, kept
                        self._rank = (Hand.FULL_HOUSE | three_rank << 16 | (three_rank < 12)
                                      | three_rank << 8 | two_rank << 4 | two_rank)
                    elif len(first) == 2 and len(second) == 2:
                        first_pair_rank = card_rank(first[0])
                        second_pair_rank = card_rank(second[0])
                        # due to sorting, the other card is at index 0, 2 or 4
                        if first[0] == hand_string[0]:
                            if second[0] == hand_string[2]:
                                other_rank = card_rank(hand_string[4])
                            else:
                                other_rank = card_rank(hand_string[2])
                        else:
                            other_rank = card_rank(hand_string[0])
                        self._rank = (Hand.TWO_PAIR | first_pair_rank << 16 | first_pair_rank << 12
                                      | second_pair_rank << 8 | second_pair_rank << 4 | other_rank)
                else:
                    kind_rank = card_rank(first[0])
                    others_rank = 0
                    for card in cards:
                        rank = card_rank(card)
                        if rank != kind_rank:
                            others_rank = (others_rank << 4) | rank
                    if len(first) == 3:
                        self._rank = (Hand.THREE_OF_A_KIND | kind_rank << 16 | kind_rank << 12
                                      | kind_rank << 8 | others_rank)
                    else:
                        self._rank = Hand.PAIR | kind_rank << 16 | kind_rank << 12 | others_rank
        else:
            self._rank = 0
            for card in cards:
                self._rank = (self._rank << 4) | card_rank(card)

    @property
    def rank(self):
        return self._rank

    def __str__(self):
        return ''.join(self._cards)


class Player(Hand):
    def __init__(self, name):
        Hand.__init__(self)
        self.name = name
        self.wins = 0
        self.hand_type_counts = [0] * 10

    def score_hand(self):
        self.score()
        self.hand_type_counts[self.rank >> 20] += 1

    def won_hand(self):
        self.wins += 1


def play_hands(players):
    card_deck = CardDeck()
    hands_played = 0
    while True:
        card_deck.shuffle()
        for player in players:
            player.clear()
        for _ in range(5):
            for player in players:
                player.take_card(card_deck.deal_one_card())
        for player in players:
            player.score_hand()
        hands_played += 1

        highest_rank = 0
        for player in players:
            if player.rank > highest_rank:
                highest_rank = player.rank
        for player in players:
            if player.rank == highest_rank:  # ties count as wins for each
                player.won_hand()
        if hands_played >= 2000:
            break


# (wins, hand type counts) of each player in one iteration: the original's expectations for
# its 120 iterations, over 120
EXPECTED = [
    (501, [1005, 850, 84, 42, 12, 3, 4, 0, 0, 0]),
    (504, [1003, 830, 98, 51, 10, 3, 4, 1, 0, 0]),
    (512, [1010, 831, 92, 51, 9, 4, 3, 0, 0, 0]),
    (483, [1011, 837, 92, 48, 7, 4, 1, 0, 0, 0]),
]


def run_one_iteration():
    RNG.reset()
    players = [Player("Player %d" % (i + 1)) for i in range(4)]
    play_hands(players)
    return players


def check(players):
    got = [(p.wins, p.hand_type_counts) for p in players]
    assert got == EXPECTED, got


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 UniPoker: poker hands ranked by regexps'
    runner.bench_time_func('unipoker', bench)
