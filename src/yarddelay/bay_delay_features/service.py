from collections import Counter, defaultdict
from .contracts import Candidate, bm25, content, rank_fuse, reachable, text_counts
from ..wagon_request.service import eligible_terms


def universe(view, request, groups):
    for entry in view.records:
        if entry['kind'] != 'bay' or not reachable(entry, request) or entry['id'] in view.masked:
            continue
        allowed = entry.get('groups', ())
        if allowed and not set(allowed).intersection(groups):
            continue
        yield entry


def query_terms(request):
    included, excluded = eligible_terms(request)
    include = set(text_counts(' '.join(included)))
    exclude = set(text_counts(' '.join(excluded)))
    return include - exclude, exclude


def postings(entries, banned):
    by_id = {}
    keyword_index = defaultdict(dict)
    lengths = {}
    for entry in entries:
        counts = text_counts(content(entry))
        if banned & counts.keys():
            continue
        identity = entry['id']
        by_id[identity] = entry
        lengths[identity] = sum(counts.values())
        for word, count in counts.items():
            keyword_index[word][identity] = count
    return by_id, keyword_index, lengths


def lexical(entries, query, banned):
    index, inverted, lengths = postings(entries, banned)
    if not query or not lengths:
        return []
    mean_length = sum(lengths.values()) / len(lengths)
    frequencies = {term: len(inverted.get(term, {})) for term in query}
    matches = defaultdict(set)
    for term in query:
        for identity in inverted.get(term, {}):
            matches[identity].add(term)
    result = []
    for identity, on in matches.items():
        bag = text_counts(content(index[identity]))
        score = bm25(sorted(on), bag, frequencies, len(lengths), mean_length)
        result.append(Candidate(index[identity], score, ('postings',), frozenset(on)))
    return sorted(result, key=lambda hit: (-hit.strength, hit.identity))


def fuse(lists):
    # Preserve rank rather than combining incompatible scores.
    details = {hit.identity: hit.row for hits in lists.values() for hit in hits}
    evidence = defaultdict(set)
    for hits in lists.values():
        for hit in hits:
            evidence[hit.identity].update(hit.terms)
    fused = rank_fuse({source: (hit.identity for hit in hits) for source, hits in lists.items()})
    return sorted((Candidate(details[identity], score, channels, frozenset(evidence[identity]))
                   for identity, (score, channels) in fused.items()), key=lambda x: (-x.strength, x.identity))


def retrieve(view, request, groups):
    keys, excluded = query_terms(request)
    choices = tuple(universe(view, request, groups))
    priorities = []
    for bay in choices:
        attributes = bay.get('attributes', {})
        if excluded.intersection(text_counts(content(bay))):
            continue
        tracks = attributes.get('track_groups', [])
        approach = request.facts.get('track_group')
        if isinstance(tracks, list) and approach and approach in tracks:
            priorities.append(Candidate(bay, 1.0, ('track-geometry',), frozenset((approach,))))
    return fuse({'track-entry': sorted(priorities, key=lambda hit: hit.identity),
                 'unload-type': lexical(choices, keys, excluded)}), {'track_group': request.facts.get('track_group')}


def recall_channel_receipt(candidates, view):
    sources = Counter()
    admission_pairs = set()
    for hit in candidates:
        for channel in hit.channels:
            channel_key = (hit.identity, channel)
            if channel_key in admission_pairs:
                continue
            admission_pairs.add(channel_key)
            sources[channel] += 1
    facets = {}
    for hit in candidates:
        attributes = hit.row.get('attributes', {})
        bay_zone = attributes.get('bay_group')
        if isinstance(bay_zone, str):
            facets.setdefault('bay_group', set()).add(bay_zone)
        route_end = attributes.get('outbound_section')
        if isinstance(route_end, str):
            facets.setdefault('outbound_section', set()).add(route_end)
    return {'view_generation':view.generation, 'source_counts':dict(sorted(sources.items())),
            'facet_cardinality':{key:len(values) for key,values in sorted(facets.items())}}
