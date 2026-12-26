import 'package:flutter/material.dart';

/// The desktop's turtle (`apps/web/src/ui/icons/player.tsx`): Material has
/// none.
class TurtleIcon extends StatelessWidget {
  const TurtleIcon({super.key, this.active = false});

  /// Drawn a bit heavier while it is at work.
  final bool active;

  @override
  Widget build(BuildContext context) {
    final t = IconTheme.of(context);
    return CustomPaint(
      size: Size.square(t.size ?? 24),
      painter: _Turtle(
        t.color ?? Theme.of(context).colorScheme.onSurface,
        active ? 2.6 : 1.8,
      ),
    );
  }
}

class _Turtle extends CustomPainter {
  const _Turtle(this.color, this.width);
  final Color color;
  final double width;

  static final _shape = Path()
    ..moveTo(4, 15.5)
    ..arcToPoint(const Offset(17, 15.5), radius: const Radius.circular(6.5))
    ..close()
    ..moveTo(17, 13.5)
    ..cubicTo(17.3, 11.5, 18.2, 10.5, 19.5, 10.5)
    ..arcToPoint(const Offset(21.5, 12.5), radius: const Radius.circular(2))
    ..cubicTo(21.5, 14.4, 19.9, 15.5, 17, 15.5)
    ..moveTo(6.5, 15.5)
    ..lineTo(6.5, 18)
    ..moveTo(14.5, 15.5)
    ..lineTo(14.5, 18)
    ..moveTo(8.5, 15.5)
    ..lineTo(10.5, 12)
    ..lineTo(12.5, 15.5);

  @override
  void paint(Canvas canvas, Size size) {
    canvas
      ..scale(size.width / 24)
      ..drawPath(
        _shape,
        Paint()
          ..color = color
          ..style = PaintingStyle.stroke
          ..strokeWidth = width
          ..strokeCap = StrokeCap.round
          ..strokeJoin = StrokeJoin.round,
      );
  }

  @override
  bool shouldRepaint(_Turtle old) => old.color != color || old.width != width;
}
