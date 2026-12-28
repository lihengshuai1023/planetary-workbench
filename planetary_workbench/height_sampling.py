"""Unambiguous sampling labels for frozen DEM checks. Zero means centre sampling."""


def valid_diameter(value):
    return type(value) in (int,float) and 0<=value<=200


def sampling(options, report=None):
    """Older reports may omit the diameter. Never guess one from a missing value."""
    if not isinstance(options,dict) or "diameter_m" not in options:
        return dict(sampling_source="unknown")
    value=options["diameter_m"]
    if not valid_diameter(value):
        return dict(sampling_source="conflict")
    # height_residuals.quadrature: one centre or 4 + 12 + 20 sector samples.
    # Old reports may record the count without repeating the frozen diameter.
    if isinstance(report,dict) and "quadrature" in report:
        points=report["quadrature"]
        if type(points) not in (int,float) or points!=(1 if value==0 else 36):
            return dict(sampling_source="conflict")
    if isinstance(report,dict) and "diameter_m" in report:
        other=report["diameter_m"]
        if not valid_diameter(other) or other!=value:
            return dict(sampling_source="conflict")
        return dict(sampling_source="matched",diameter_m=value)
    return dict(sampling_source="snapshot",diameter_m=value)

