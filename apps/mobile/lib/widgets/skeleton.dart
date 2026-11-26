import 'package:flutter/material.dart';

/// A rounded placeholder block in surfaceContainerHigh with a subtle shimmer.
/// The shimmer is off when the system asks for reduced motion.
class Skeleton extends StatefulWidget {
  const Skeleton({super.key, this.width, this.height, this.radius = 4});
  final double? width, height;
  final double radius;

  @override
  State<Skeleton> createState() => _SkeletonState();
}

class _SkeletonState extends State<Skeleton>
    with SingleTickerProviderStateMixin {
  AnimationController? _c;

  void _sync(bool animate) {
    if (animate && _c == null) {
      _c = AnimationController(
        vsync: this,
        duration: const Duration(milliseconds: 1400),
      )..repeat(reverse: true);
    } else if (!animate && _c != null) {
      _c!.dispose();
      _c = null;
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final mq = MediaQuery.maybeOf(context);
    _sync(
      !((mq?.disableAnimations ?? false) ||
          (mq?.accessibleNavigation ?? false)),
    );
  }

  @override
  void dispose() {
    _c?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    Widget box(Color c) => Container(
      width: widget.width,
      height: widget.height,
      decoration: BoxDecoration(
        color: c,
        borderRadius: BorderRadius.circular(widget.radius),
      ),
    );
    final c = _c;
    final child = c == null
        ? box(cs.surfaceContainerHigh)
        : AnimatedBuilder(
            animation: c,
            builder: (context, _) => box(
              Color.lerp(
                cs.surfaceContainerHigh,
                cs.surfaceContainerHighest,
                c.value,
              )!,
            ),
          );
    return ExcludeSemantics(child: child);
  }
}

/// A text-line placeholder.
class SkeletonLine extends StatelessWidget {
  const SkeletonLine({super.key, this.width, this.height = 12});
  final double? width;
  final double height;

  @override
  Widget build(BuildContext context) =>
      Skeleton(width: width, height: height, radius: height / 2);
}

/// A 2:3 cover placeholder.
class SkeletonCover extends StatelessWidget {
  const SkeletonCover({super.key, required this.width});
  final double width;

  @override
  Widget build(BuildContext context) =>
      Skeleton(width: width, height: width * 1.5, radius: 4);
}
