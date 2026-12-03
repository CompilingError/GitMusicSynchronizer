"""Publish one music source using its scanner and its existing index."""


def publish(roots, index, source, catalog_factory):
    if source not in roots:
        raise ValueError("Set the Opus directory with setup host --opus-root")
    root = roots[source]
    catalog = catalog_factory(root, source, roots.get("opus") if source == "main" else None)
    print(f"Scanning {source} source: {root}", flush=True)
    revision, changed, total, unreadable = index.publish(source, root, catalog.scan)
    print(f"Published {source} revision {revision}: {changed} changed, {total} indexed, "
          f"{unreadable} unreadable")
