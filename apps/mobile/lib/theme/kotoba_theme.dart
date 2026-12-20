import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../state/reading_settings.dart' show HighlightStrength;

/// Transparent, edge-to-edge system bars with icons that contrast with the
/// theme's surface (dark icons on light, light icons on dark).
SystemUiOverlayStyle kotobaOverlayStyle(Brightness b) {
  final light = b == Brightness.light;
  final icons = light ? Brightness.dark : Brightness.light;
  return SystemUiOverlayStyle(
    statusBarColor: Colors.transparent,
    statusBarIconBrightness: icons,
    statusBarBrightness: b,
    systemNavigationBarColor: Colors.transparent,
    systemNavigationBarIconBrightness: icons,
    systemNavigationBarDividerColor: Colors.transparent,
    systemNavigationBarContrastEnforced: false,
  );
}

/// Kotoba's static, colourless theme (same neutrals as the desktop app; the
/// covers are the only colour). All hex values live in this file; widgets use
/// colour roles from [ColorScheme].
const ColorScheme _light = ColorScheme(
  brightness: Brightness.light,
  primary: Color(0xFF1D1D1F),
  onPrimary: Color(0xFFFFFFFF),
  primaryContainer: Color(0xFFE8E8ED),
  onPrimaryContainer: Color(0xFF1D1D1F),
  secondary: Color(0xFF48484A),
  onSecondary: Color(0xFFFFFFFF),
  secondaryContainer: Color(0xFFE8E8ED),
  onSecondaryContainer: Color(0xFF1D1D1F),
  tertiary: Color(0xFF6E6E73),
  onTertiary: Color(0xFFFFFFFF),
  tertiaryContainer: Color(0xFFEFEFF4),
  onTertiaryContainer: Color(0xFF1D1D1F),
  error: Color(0xFFB3261E),
  onError: Color(0xFFFFFFFF),
  errorContainer: Color(0xFFF9DEDC),
  onErrorContainer: Color(0xFF410E0B),
  surface: Color(0xFFFFFFFF),
  onSurface: Color(0xFF1D1D1F),
  // 4.5:1 on surfaceContainerHigh too (#6E6E73 was 4.42:1).
  onSurfaceVariant: Color(0xFF68686D),
  surfaceDim: Color(0xFFE5E5EA),
  surfaceBright: Color(0xFFFFFFFF),
  surfaceContainerLowest: Color(0xFFFFFFFF),
  surfaceContainerLow: Color(0xFFFAFAFA),
  surfaceContainer: Color(0xFFF5F5F7),
  surfaceContainerHigh: Color(0xFFEFEFF2),
  surfaceContainerHighest: Color(0xFFE8E8ED),
  outline: Color(0xFF8E8E93),
  outlineVariant: Color(0xFFE5E5EA),
  shadow: Color(0xFF000000),
  scrim: Color(0xFF000000),
  inverseSurface: Color(0xFF2C2C2E),
  onInverseSurface: Color(0xFFF5F5F7),
  inversePrimary: Color(0xFFE8E8E8),
  surfaceTint: Color(0x00000000),
);

const ColorScheme _dark = ColorScheme(
  brightness: Brightness.dark,
  primary: Color(0xFFE8E8E8),
  onPrimary: Color(0xFF111111),
  primaryContainer: Color(0xFF3A3A3C),
  onPrimaryContainer: Color(0xFFF5F5F7),
  secondary: Color(0xFFC7C7CC),
  onSecondary: Color(0xFF1E1E1E),
  secondaryContainer: Color(0xFF3A3A3C),
  onSecondaryContainer: Color(0xFFF5F5F7),
  tertiary: Color(0xFF98989D),
  onTertiary: Color(0xFF1E1E1E),
  tertiaryContainer: Color(0xFF2C2C2E),
  onTertiaryContainer: Color(0xFFF5F5F7),
  error: Color(0xFFFF6961),
  onError: Color(0xFF410E0B),
  errorContainer: Color(0xFF8C1D18),
  onErrorContainer: Color(0xFFF9DEDC),
  surface: Color(0xFF1E1E1E),
  onSurface: Color(0xFFF5F5F7),
  onSurfaceVariant: Color(0xFF98989D),
  surfaceDim: Color(0xFF181818),
  surfaceBright: Color(0xFF3A3A3C),
  surfaceContainerLowest: Color(0xFF181818),
  surfaceContainerLow: Color(0xFF232323),
  surfaceContainer: Color(0xFF2A2A2A),
  surfaceContainerHigh: Color(0xFF2C2C2E),
  surfaceContainerHighest: Color(0xFF3A3A3C),
  outline: Color(0xFF6E6E73),
  outlineVariant: Color(0xFF3A3A3C),
  shadow: Color(0xFF000000),
  scrim: Color(0xFF000000),
  inverseSurface: Color(0xFFF5F5F7),
  onInverseSurface: Color(0xFF1E1E1E),
  inversePrimary: Color(0xFF1D1D1F),
  surfaceTint: Color(0x00000000),
);

ThemeData kotobaTheme(Brightness b) {
  final cs = b == Brightness.dark ? _dark : _light;
  final base = ThemeData(
    useMaterial3: true,
    colorScheme: cs,
    fontFamily: 'Roboto',
    brightness: b,
    // Android's own defaults, on every platform: 48dp touch areas and
    // standard density. (Flutter shrinks both on desktop, so the Linux dev
    // build would otherwise lay out tighter than the phone.)
    materialTapTargetSize: MaterialTapTargetSize.padded,
    visualDensity: VisualDensity.standard,
  );
  final text = base.textTheme.apply(
    bodyColor: cs.onSurface,
    displayColor: cs.onSurface,
    fontFamily: 'Roboto',
  );
  const clear = Colors.transparent;
  const minTarget = Size(64, 48);
  return base.copyWith(
    scaffoldBackgroundColor: cs.surface,
    canvasColor: cs.surface,
    textTheme: text,
    dividerColor: cs.outlineVariant,
    dividerTheme: DividerThemeData(color: cs.outlineVariant, space: 1),
    appBarTheme: AppBarTheme(
      backgroundColor: cs.surface,
      foregroundColor: cs.onSurface,
      surfaceTintColor: clear,
      scrolledUnderElevation: 0,
      elevation: 0,
      systemOverlayStyle: kotobaOverlayStyle(b),
      // No titleTextStyle: it would also override SliverAppBar.large's
      // headlineMedium expanded title. M3 defaults give titleLarge collapsed.
    ),
    navigationBarTheme: NavigationBarThemeData(
      height: 72,
      backgroundColor: cs.surfaceContainer,
      surfaceTintColor: clear,
      indicatorColor: cs.secondaryContainer,
      elevation: 0,
      labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
      iconTheme: WidgetStateProperty.resolveWith(
        (s) => IconThemeData(
          color: s.contains(WidgetState.selected)
              ? cs.onSecondaryContainer
              : cs.onSurfaceVariant,
        ),
      ),
      labelTextStyle: WidgetStateProperty.resolveWith(
        (s) => text.labelMedium!.copyWith(
          color: s.contains(WidgetState.selected)
              ? cs.onSurface
              : cs.onSurfaceVariant,
        ),
      ),
    ),
    cardTheme: CardThemeData(
      color: cs.surfaceContainerLow,
      surfaceTintColor: clear,
      elevation: 0,
      margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: cs.outlineVariant),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: cs.primary,
        foregroundColor: cs.onPrimary,
        minimumSize: minTarget,
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        foregroundColor: cs.onSurface,
        side: BorderSide(color: cs.outlineVariant),
        minimumSize: minTarget,
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(
        foregroundColor: cs.onSurface,
        minimumSize: minTarget,
      ),
    ),
    snackBarTheme: SnackBarThemeData(
      backgroundColor: cs.inverseSurface,
      contentTextStyle: text.bodyMedium!.copyWith(color: cs.onInverseSurface),
      actionTextColor: cs.inversePrimary,
      behavior: SnackBarBehavior.floating,
    ),
    bottomSheetTheme: BottomSheetThemeData(
      backgroundColor: cs.surfaceContainerLow,
      surfaceTintColor: clear,
      showDragHandle: true,
      dragHandleColor: cs.outlineVariant,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(28)),
      ),
    ),
    listTileTheme: ListTileThemeData(
      iconColor: cs.onSurfaceVariant,
      subtitleTextStyle: text.bodyMedium!.copyWith(color: cs.onSurfaceVariant),
      minVerticalPadding: 8,
    ),
    searchBarTheme: SearchBarThemeData(
      backgroundColor: WidgetStatePropertyAll(cs.surfaceContainerHigh),
      surfaceTintColor: const WidgetStatePropertyAll(clear),
      elevation: const WidgetStatePropertyAll(0),
      textStyle: WidgetStatePropertyAll(text.bodyLarge),
    ),
    searchViewTheme: SearchViewThemeData(
      backgroundColor: cs.surface,
      surfaceTintColor: clear,
    ),
    // Disabled switches fade (M3: 38% content, 12% container), so they
    // don't look like they can be flipped.
    switchTheme: SwitchThemeData(
      thumbColor: WidgetStateProperty.resolveWith((s) {
        final on = s.contains(WidgetState.selected);
        if (s.contains(WidgetState.disabled)) {
          return on ? cs.surface : cs.onSurface.withValues(alpha: 0.38);
        }
        return on ? cs.onPrimary : cs.outline;
      }),
      trackColor: WidgetStateProperty.resolveWith((s) {
        final on = s.contains(WidgetState.selected);
        if (s.contains(WidgetState.disabled)) {
          return on
              ? cs.onSurface.withValues(alpha: 0.12)
              : cs.surfaceContainerHighest.withValues(alpha: 0.12);
        }
        return on ? cs.primary : cs.surfaceContainerHighest;
      }),
      trackOutlineColor: WidgetStateProperty.resolveWith((s) {
        if (s.contains(WidgetState.selected)) return clear;
        return s.contains(WidgetState.disabled)
            ? cs.onSurface.withValues(alpha: 0.12)
            : cs.outline;
      }),
    ),
    // Inactive tracks: outlineVariant was 1.26:1 against the surface.
    sliderTheme: SliderThemeData(
      activeTrackColor: cs.primary,
      inactiveTrackColor: inactiveTrack(cs),
      thumbColor: cs.primary,
    ),
    progressIndicatorTheme: ProgressIndicatorThemeData(
      color: cs.primary,
      linearTrackColor: inactiveTrack(cs),
      circularTrackColor: inactiveTrack(cs),
    ),
    chipTheme: ChipThemeData(
      backgroundColor: cs.surfaceContainerLow,
      selectedColor: cs.secondaryContainer,
      side: BorderSide(color: cs.outlineVariant),
      labelStyle: text.labelLarge,
    ),
    dialogTheme: DialogThemeData(
      backgroundColor: cs.surfaceContainerHigh,
      surfaceTintColor: clear,
      titleTextStyle: text.headlineSmall,
      contentTextStyle: text.bodyMedium!.copyWith(color: cs.onSurfaceVariant),
    ),
  );
}

/// Behind the sentence being read. Strong is at least 3:1 against the page,
/// with the text on it still over 4.5:1.
Color sentenceHighlight(ColorScheme cs, HighlightStrength s) {
  final dark = cs.brightness == Brightness.dark;
  return switch (s) {
    HighlightStrength.subtle => cs.onSurface.withValues(
      alpha: dark ? 0.05 : 0.06,
    ),
    HighlightStrength.normal => cs.onSurface.withValues(
      alpha: dark ? 0.09 : 0.11,
    ),
    HighlightStrength.strong => cs.outline,
  };
}

/// The line under the word being read: its colour and thickness.
(Color, double) wordHighlight(ColorScheme cs, HighlightStrength s) =>
    switch (s) {
      HighlightStrength.subtle => (
        cs.onSurfaceVariant.withValues(alpha: 0.6),
        1,
      ),
      HighlightStrength.normal => (cs.onSurfaceVariant, 1),
      HighlightStrength.strong => (cs.onSurface, 3),
    };

/// The unfilled part of a slider or progress bar: visible against the
/// surface (3:1 for a graphical element).
Color inactiveTrack(ColorScheme cs) => cs.outline.withValues(alpha: 0.4);
