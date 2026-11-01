"""House maintenance tracker.

Items are kept as one JSON file each. Three categories, identified by the
letter prefix of the item ID:

    R  Corrective Maintenance   (repairs)
    Q  Proactive Maintenance    (improvements)
    P  Ongoing Maintenance      (recurring preventative tasks)

The biweekly report (summary page plus one sheet per item) is rendered with
LaTeX. The "Evolution" column is computed from each item's dated log and
history, so nothing on the report is filled in by hand.
"""

__version__ = "0.6.0"
