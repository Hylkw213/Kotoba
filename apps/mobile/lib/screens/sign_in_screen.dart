import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../protocol/server_address.dart';
import '../protocol/server_finder.dart';
import '../state/app_state.dart';

/// Signing in on an always-on server: its password, and its address when it
/// wasn't found on this network ([server] null). Pops `true` once signed in.
class SignInScreen extends StatefulWidget {
  const SignInScreen({super.key, this.server, this.ask = ServerFinder.ask});
  final ServerInfo? server;

  /// Test seam.
  final Future<ServerInfo> Function(ServerAddress address) ask;
  @override
  State<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends State<SignInScreen> {
  final _address = TextEditingController();
  final _password = TextEditingController();
  final _passwordFocus = FocusNode();
  bool _busy = false;
  bool _shown = false;
  String? _addressError;
  String? _passwordError;
  AppState? _signingIn;

  @override
  void dispose() {
    _signingIn?.cancelPairing(); // backed out
    _address.dispose();
    _password.dispose();
    _passwordFocus.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_busy) return;
    ServerAddress? address;
    setState(() => _addressError = _passwordError = null);
    if (widget.server == null) {
      try {
        address = ServerAddress.parse(_address.text);
      } on FormatException catch (e) {
        setState(() => _addressError = e.message);
        return;
      }
    }
    if (_password.text.isEmpty) {
      setState(() => _passwordError = "Enter the server's password.");
      return;
    }
    setState(() => _busy = true);
    final app = Deps.of(context).app;
    final nav = Navigator.of(context);
    String? addressError, passwordError;
    try {
      final server = widget.server ?? await widget.ask(address!);
      if (!mounted) return;
      _signingIn = app;
      await app.signIn(server, _password.text);
      _signingIn = null;
      if (mounted) nav.pop(true);
      return;
    } on ApiException catch (e) {
      passwordError = switch (e.status) {
        401 => 'Wrong password.',
        409 =>
          'This server has no password yet. Open its web address in a '
              'browser to choose one.',
        429 => 'Too many wrong passwords. Try again in 15 minutes.',
        _ => "The server couldn't sign you in. Try again.",
      };
    } on FormatException {
      addressError = 'Something answers there, but not a Kotoba server.';
    } on TimeoutException {
      addressError = _unreachable(address);
    } on IOException {
      addressError = _unreachable(address);
    } catch (_) {
      passwordError = "The server couldn't sign you in. Try again.";
    }
    _signingIn = null;
    if (!mounted) return;
    setState(() {
      _busy = false;
      // Without an address field there is one place to say it.
      _addressError = widget.server == null ? addressError : null;
      _passwordError =
          passwordError ?? (widget.server == null ? null : addressError);
    });
    if (passwordError == null) return;
    // Typing replaces the wrong one.
    _passwordFocus.requestFocus();
    _password.selection = TextSelection(
      baseOffset: 0,
      extentOffset: _password.text.length,
    );
  }

  String _unreachable(ServerAddress? a) {
    final at = a ?? widget.server!.address;
    return "Can't reach $at. Check that the server is on, that this phone is "
        'on the same network, and that its firewall allows port ${at.port}.';
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    final muted = t.textTheme.bodyMedium?.copyWith(
      color: t.colorScheme.onSurfaceVariant,
    );
    final server = widget.server;
    final now = Deps.of(context).app.desktop;
    final replaced = now != null && now.fp != server?.fp ? now.name : null;
    return Scaffold(
      appBar: AppBar(title: Text(server?.name ?? 'Connect to a server')),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 600),
              child: AutofillGroup(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    if (server != null)
                      Text('At ${server.address}', style: muted)
                    else
                      TextField(
                        key: const Key('server-address'),
                        controller: _address,
                        readOnly: _busy, // disabled would close the keyboard
                        autofocus: true,
                        autocorrect: false,
                        keyboardType: TextInputType.url,
                        textInputAction: TextInputAction.next,
                        decoration: InputDecoration(
                          border: const OutlineInputBorder(),
                          labelText: 'Address',
                          hintText: '192.168.1.20',
                          errorText: _addressError,
                          errorMaxLines: 5,
                        ),
                      ),
                    const SizedBox(height: 16),
                    TextField(
                      key: const Key('server-password'),
                      controller: _password,
                      focusNode: _passwordFocus,
                      readOnly: _busy, // disabled would close the keyboard
                      autofocus: server != null,
                      obscureText: !_shown,
                      autocorrect: false,
                      enableSuggestions: false,
                      autofillHints: const [AutofillHints.password],
                      textInputAction: TextInputAction.done,
                      onSubmitted: (_) => _submit(),
                      decoration: InputDecoration(
                        border: const OutlineInputBorder(),
                        labelText: 'Password',
                        helperText: 'The one chosen when it was set up',
                        errorText: _passwordError,
                        errorMaxLines: 5,
                        suffixIcon: IconButton(
                          tooltip: _shown ? 'Hide password' : 'Show password',
                          onPressed: () => setState(() => _shown = !_shown),
                          icon: Icon(
                            _shown
                                ? Icons.visibility_off_rounded
                                : Icons.visibility_rounded,
                          ),
                        ),
                      ),
                    ),
                    if (replaced != null) ...[
                      const SizedBox(height: 16),
                      Text(
                        'It takes the place of $replaced. Bookmarks and places '
                        'in books that $replaced has not got yet are lost. '
                        'Downloaded books stay on this phone.',
                        key: const Key('replaces'),
                        style: muted,
                      ),
                    ],
                    const SizedBox(height: 24),
                    FilledButton(
                      key: const Key('sign-in'),
                      onPressed: _busy ? null : _submit,
                      child: Text(_busy ? 'Signing in…' : 'Sign in'),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
