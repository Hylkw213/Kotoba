import 'package:flutter/widgets.dart';

/// Forwards a listenable's notifications only when [_key] changed.
class ChangedOnly extends ChangeNotifier {
  ChangedOnly(this._source, this._key) {
    rebind();
  }
  final Listenable Function() _source;
  final Object? Function() _key;
  Listenable? _bound;
  Object? _last;

  void rebind() {
    _bound?.removeListener(_check);
    final l = _bound = _source();
    l.addListener(_check);
    _last = _key();
    notifyListeners();
  }

  void _check() {
    final k = _key();
    if (k == _last) return;
    _last = k;
    notifyListeners();
  }

  @override
  void dispose() {
    _bound?.removeListener(_check);
    super.dispose();
  }
}

/// A `ListenableBuilder` that only builds when [keyOf] changed: what
/// [builder] shows of [listenable]. A player tells its place 10 times a
/// second, and every build is a frame drawn, also one that looks the same
/// (battery).
class WhenChanged extends StatefulWidget {
  const WhenChanged({
    super.key,
    required this.listenable,
    required this.keyOf,
    required this.builder,
  });
  final Listenable listenable;
  final Object? Function() keyOf;
  final WidgetBuilder builder;

  @override
  State<WhenChanged> createState() => _WhenChangedState();
}

class _WhenChangedState extends State<WhenChanged> {
  Object? _shown;

  @override
  void initState() {
    super.initState();
    widget.listenable.addListener(_check);
  }

  @override
  void didUpdateWidget(WhenChanged old) {
    super.didUpdateWidget(old);
    if (identical(old.listenable, widget.listenable)) return;
    old.listenable.removeListener(_check);
    widget.listenable.addListener(_check);
  }

  @override
  void dispose() {
    widget.listenable.removeListener(_check);
    super.dispose();
  }

  void _check() {
    if (widget.keyOf() != _shown) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    _shown = widget.keyOf();
    return widget.builder(context);
  }
}
