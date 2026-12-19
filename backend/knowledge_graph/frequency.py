"""Count document frequency once per chunk, including overlapping substrings."""
from collections import Counter, deque
import unicodedata


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _multi_matcher(names):
    """Aho-Corasick for large name sets. Link terminal suffixes without copying their lists."""
    trie = [{}]
    words = {}
    for name in names:
        node = 0
        for char in name:
            node = trie[node].setdefault(char, len(trie))
            if node == len(trie):
                trie.append({})
        words[node] = name

    fallback = [0] * len(trie)
    terminal = [0] * len(trie)
    queue = deque(trie[0].values())
    while queue:
        node = queue.popleft()
        for char, child in trie[node].items():
            queue.append(child)
            suffix = fallback[node]
            while suffix and char not in trie[suffix]:
                suffix = fallback[suffix]
            suffix = fallback[child] = trie[suffix].get(char, 0)
            terminal[child] = suffix if suffix in words else terminal[suffix]

    def match(text):
        state = 0
        seen = set()
        for char in text:
            while state and char not in trie[state]:
                state = fallback[state]
            state = trie[state].get(char, 0)
            hit = state if state in words else terminal[state]
            # Every suffix of a previously visited match has been counted too.
            while hit and hit not in seen:
                seen.add(hit)
                hit = terminal[hit]
        return (words[index] for index in seen)

    return match


def frequent_names(names, chunks, threshold):
    """Input names are normalized. Skip even text normalization when no aliases are proposed."""
    if not names or len(chunks) < threshold:
        return set()
    texts = (normalize(chunk.text) for chunk in chunks)
    if len(names) < 512:
        # Native substring search is faster with only a few candidate terms.
        pending = set(names)
        counts = Counter()
        for text in texts:
            for name in [name for name in pending if name in text]:
                counts[name] += 1
                if counts[name] >= threshold:
                    pending.remove(name)
            if not pending:
                break
        return set(names) - pending
    match = _multi_matcher(names)
    counts = Counter()
    for text in texts:
        counts.update(match(text))
    return {name for name, count in counts.items() if count >= threshold}
