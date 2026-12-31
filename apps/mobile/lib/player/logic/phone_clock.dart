/// The time, but never back by the little Android corrects its clock with now
/// and then: of two places the one read later always has the higher time. A
/// clock that was really set back is followed (the desktop notices: the same
/// limit as its `HELD_UP_S`).
DateTime phoneNow() => risingTime(DateTime.now());

DateTime _last = DateTime.fromMillisecondsSinceEpoch(0);

DateTime risingTime(DateTime now) {
  final ahead = _last.millisecondsSinceEpoch - now.millisecondsSinceEpoch;
  return _last = ahead < 0 || ahead > 90000
      ? now
      : _last.add(const Duration(milliseconds: 1));
}
