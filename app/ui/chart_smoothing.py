"""用于 Qt Charts 折线的轻度单调插值；原始数据点保持不变。"""

from PySide6.QtCore import QPointF


def smooth_points(points, strength=0.4):
    """在相邻点间补点，曲线不越过该段两端的数值范围。"""
    if len(points) < 3:
        return list(points)
    slopes = [(b.y() - a.y()) / (b.x() - a.x()) if b.x() > a.x() else 0.0
              for a, b in zip(points, points[1:])]
    tangents = [slopes[0]]
    for left, right in zip(slopes, slopes[1:]):
        tangents.append(0.0 if left * right <= 0 else 2 * left * right / (left + right))
    tangents.append(slopes[-1])
    result = []
    for index, start in enumerate(points[:-1]):
        end = points[index + 1]
        dx = end.x() - start.x()
        if dx <= 0:
            result.append(start)
            continue
        handle = strength * dx / 3
        x0, y0 = start.x() + handle, start.y() + handle * tangents[index]
        x1, y1 = end.x() - handle, end.y() - handle * tangents[index + 1]
        result.append(start)
        for step in range(1, 6):
            t = step / 6
            x = ((1-t)**3 * start.x() + 3*(1-t)**2*t*x0
                 + 3*(1-t)*t**2*x1 + t**3*end.x())
            value = ((1-t)**3 * start.y() + 3*(1-t)**2*t*y0
                     + 3*(1-t)*t**2*y1 + t**3*end.y())
            result.append(QPointF(x,
                                  min(max(value, min(start.y(), end.y())), max(start.y(), end.y()))))
    result.append(points[-1])
    return result
