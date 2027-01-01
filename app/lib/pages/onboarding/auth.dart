import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

import 'package:font_awesome_flutter/font_awesome_flutter.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/onboarding/widgets/onboarding_card.dart';
import 'package:omi/providers/auth_provider.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/ui/selfhost/remind_brand.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/l10n_extensions.dart';

class AuthComponent extends StatefulWidget {
  final VoidCallback onSignIn;

  const AuthComponent({super.key, required this.onSignIn});

  @override
  State<AuthComponent> createState() => _AuthComponentState();
}

class _AuthComponentState extends State<AuthComponent> {
  final _buttonsTop = GlobalKey();
  late final VoidCallback _releaseFeedbackClearance;
  final _serverUrlController = TextEditingController();
  final _emailController = TextEditingController();
  final _passwordController = TextEditingController();
  final _nameController = TextEditingController();
  bool _isRegisterMode = false;
  bool _obscurePassword = true;
  bool _canRegister = true;
  bool _hasUsers = true;
  bool _editingServerUrl = false;
  bool _probingServer = false;
  SelfhostServerProbe? _serverProbe;
  String? _serverError;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();
    // Sign-in errors are shown from the provider on the global navigator, so they float above the
    // buttons through the root clearance rather than a page OmiFeedbackClearance.
    _releaseFeedbackClearance = OmiFeedback.claimBottomClearance(_clearSignInButtons);
    if (Env.selfhostedAuth) {
      final initialUrl = (Env.apiBaseUrl ?? '').trim().replaceFirst(RegExp(r'/+$'), '');
      _serverUrlController.text = initialUrl;
      _editingServerUrl = initialUrl.isEmpty;
      if (initialUrl.isNotEmpty) {
        WidgetsBinding.instance.addPostFrameCallback((_) => _probeAndApplyServer(initialUrl, persist: false));
      }
    }
  }

  Future<bool> _probeAndApplyServer(String rawUrl, {bool persist = true}) async {
    final trimmed = rawUrl.trim();
    if (trimmed.isEmpty) {
      setState(() {
        _serverProbe = null;
        _serverError = 'Enter your server URL (for example https://omi.example.com).';
        _editingServerUrl = true;
      });
      return false;
    }
    String normalized;
    try {
      normalized = BackendUrlOverride.parse(trimmed).url;
    } on FormatException catch (e) {
      setState(() {
        _serverProbe = null;
        _serverError = e.message;
        _editingServerUrl = true;
      });
      return false;
    }
    setState(() {
      _probingServer = true;
      _serverError = null;
    });
    final provider = context.read<AuthenticationProvider>();
    final probe = await provider.probeSelfhostServer(normalized);
    if (!mounted) return false;
    if (!probe.healthy) {
      setState(() {
        _probingServer = false;
        _serverProbe = probe;
        _serverError = probe.error ?? 'Could not connect to server.';
      });
      return false;
    }
    if (persist) {
      provider.applySelfhostServerUrl(normalized);
    }
    final mode = probe.authMode;
    setState(() {
      _probingServer = false;
      _serverProbe = probe;
      _serverError = null;
      _editingServerUrl = false;
      _serverUrlController.text = normalized.replaceFirst(RegExp(r'/+$'), '');
      if (mode != null) {
        _canRegister = mode.canRegister;
        _hasUsers = mode.hasUsers;
        if (!mode.canRegister) {
          _isRegisterMode = false;
        } else if (!mode.hasUsers) {
          _isRegisterMode = true;
        }
      }
    });
    return true;
  }

  Future<void> _submitSelfhostAuth(AuthenticationProvider provider) async {
    FocusManager.instance.primaryFocus?.unfocus();
    final currentServer = (Env.apiBaseUrl ?? '').trim();
    if (_editingServerUrl || currentServer.isEmpty) {
      final ok = await _probeAndApplyServer(_serverUrlController.text, persist: true);
      if (!ok || !mounted) return;
    } else if (SharedPreferencesUtil().customBackendUrl.trim().isEmpty) {
      try {
        provider.applySelfhostServerUrl(currentServer);
      } on FormatException {
        // Keep current runtime URL if it cannot be normalized.
      }
    }
    final email = _emailController.text.trim();
    final password = _passwordController.text;
    if (email.isEmpty || !email.contains('@')) {
      setState(() => _errorMessage = 'Enter a valid email address.');
      return;
    }
    if (password.isEmpty) {
      setState(() => _errorMessage = 'Enter your password.');
      return;
    }
    if (_isRegisterMode && password.length < 8) {
      setState(() => _errorMessage = 'Password must be at least 8 characters.');
      return;
    }
    setState(() => _errorMessage = null);
    OmiHaptics.selection();
    final err = _isRegisterMode
        ? await provider.onSelfhostRegister(
            email: email,
            password: password,
            displayName: _nameController.text.trim(),
            onSignIn: widget.onSignIn,
          )
        : await provider.onSelfhostSignIn(
            email: email,
            password: password,
            onSignIn: widget.onSignIn,
          );
    if (mounted && err != null) {
      setState(() => _errorMessage = err);
    }
  }

  @override
  void dispose() {
    _releaseFeedbackClearance();
    _serverUrlController.dispose();
    _emailController.dispose();
    _passwordController.dispose();
    _nameController.dispose();
    super.dispose();
  }

  /// Lifts toasts above the sign-in buttons, measured when the toast is shown: text size and
  /// scrolling move them.
  double _clearSignInButtons(BuildContext context) {
    final marker = _buttonsTop.currentContext?.findRenderObject();
    if (marker is! RenderBox || !marker.attached) return 0;
    final media = MediaQuery.of(context);
    final bottom = media.size.height - media.viewPadding.bottom;
    return math.max(0, bottom - marker.localToGlobal(Offset.zero).dy);
  }

  @override
  Widget build(BuildContext context) {
    return Consumer<AuthenticationProvider>(
      builder: (context, provider, child) {
        return OnboardingStep(
          card: OnboardingCard(
            padding: const EdgeInsets.fromLTRB(OmiSpacing.xxl, 26, OmiSpacing.xxl, OmiSpacing.xs),
            content: [
              // Loading indicator or spacing
              SizedBox(
                height: 20,
                child: provider.loading ? const Center(child: OmiSpinner(size: OmiSpinnerSize.small)) : null,
              ),

              if (provider.isSelfhostAuth) ...[
                const RemindGradientFrame(
                  borderRadius: 18,
                  strokeWidth: 1.4,
                  child: RemindBrandMark(size: 54),
                ),
                const SizedBox(height: 12),
                Text(
                  'reMIND',
                  style: TextStyle(
                    color: OmiColors.textPrimary,
                    fontSize: 36,
                    fontWeight: FontWeight.w400,
                    height: 1.05,
                    fontFamily: 'InstrumentSerif',
                  ),
                  textAlign: TextAlign.center,
                ),
                const SizedBox(height: 4),
                Text(
                  'PRIVATE VOICE & MEMORY NODE',
                  style: OmiType.monoCaption.copyWith(color: OmiColors.cyber, letterSpacing: 1.1),
                  textAlign: TextAlign.center,
                ),
              ] else
                // Title text
                Text(
                  context.l10n.speakTranscribeSummarize,
                  style: TextStyle(
                    color: OmiColors.textPrimary,
                    fontSize: 32,
                    fontWeight: FontWeight.bold,
                    height: 1.2,
                    fontFamily: 'Manrope',
                  ),
                  textAlign: TextAlign.center,
                ),

              SizedBox(height: provider.isSelfhostAuth ? 18 : 32),

              // Where the sign-in buttons start; toasts float above it.
              SizedBox(key: _buttonsTop, width: double.infinity),

              if (provider.isSelfhostAuth) ...[
                _buildSelfhostServerSection(provider),
                const SizedBox(height: 16),
                Text(
                  _isRegisterMode && !_hasUsers
                      ? 'First-Time Server Setup'
                      : (_isRegisterMode ? 'Create Local Account' : 'Sign In'),
                  style: TextStyle(
                    color: OmiColors.textPrimary,
                    fontSize: 16,
                    fontWeight: FontWeight.w600,
                    fontFamily: 'Manrope',
                  ),
                  textAlign: TextAlign.center,
                ),
                const SizedBox(height: 4),
                Text(
                  'Accounts and recordings stay on your server.',
                  style: TextStyle(
                    color: OmiColors.textPrimary.withValues(alpha: 0.65),
                    fontSize: 12,
                    fontFamily: 'Manrope',
                  ),
                  textAlign: TextAlign.center,
                ),
                const SizedBox(height: 14),
                if (_isRegisterMode) ...[
                  TextField(
                    controller: _nameController,
                    textInputAction: TextInputAction.next,
                    textCapitalization: TextCapitalization.words,
                    style: TextStyle(color: OmiColors.textPrimary),
                    decoration: InputDecoration(
                      labelText: 'Name (optional)',
                      filled: true,
                      fillColor: OmiColors.surface1,
                      border: OutlineInputBorder(borderRadius: BorderRadius.circular(14)),
                    ),
                  ),
                  const SizedBox(height: 12),
                ],
                TextField(
                  controller: _emailController,
                  keyboardType: TextInputType.emailAddress,
                  autocorrect: false,
                  textInputAction: TextInputAction.next,
                  style: TextStyle(color: OmiColors.textPrimary),
                  decoration: InputDecoration(
                    labelText: 'Email',
                    filled: true,
                    fillColor: OmiColors.surface1,
                    border: OutlineInputBorder(borderRadius: BorderRadius.circular(14)),
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _passwordController,
                  obscureText: _obscurePassword,
                  textInputAction: TextInputAction.done,
                  onSubmitted: (_) => provider.loading ? null : _submitSelfhostAuth(provider),
                  style: TextStyle(color: OmiColors.textPrimary),
                  decoration: InputDecoration(
                    labelText: 'Password',
                    filled: true,
                    fillColor: OmiColors.surface1,
                    border: OutlineInputBorder(borderRadius: BorderRadius.circular(14)),
                    suffixIcon: IconButton(
                      icon: Icon(_obscurePassword ? Icons.visibility_off : Icons.visibility),
                      onPressed: () => setState(() => _obscurePassword = !_obscurePassword),
                    ),
                  ),
                ),
                if (_errorMessage != null) ...[
                  const SizedBox(height: 10),
                  Text(
                    _errorMessage!,
                    style: const TextStyle(color: Colors.redAccent, fontSize: 13),
                    textAlign: TextAlign.center,
                  ),
                ],
                const SizedBox(height: 16),
                SizedBox(
                  width: double.infinity,
                  height: 52,
                  child: ElevatedButton(
                    onPressed: provider.loading ? null : () => _submitSelfhostAuth(provider),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: OmiColors.accent,
                      foregroundColor: OmiColors.onAccent,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(26)),
                    ),
                    child: Text(
                      _isRegisterMode ? 'Create Local Account' : 'Sign In',
                      style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600, fontFamily: 'Manrope'),
                    ),
                  ),
                ),
                if (_canRegister) ...[
                  const SizedBox(height: 8),
                  TextButton(
                    onPressed: provider.loading
                        ? null
                        : () => setState(() {
                              _isRegisterMode = !_isRegisterMode;
                              _errorMessage = null;
                            }),
                    child: Text(
                      _isRegisterMode ? 'Already have an account? Sign In' : 'Need an account? Create one',
                      style: TextStyle(color: OmiColors.textPrimary.withValues(alpha: 0.85)),
                    ),
                  ),
                ],
              ] else ...[
              // Sign in buttons
              if (!provider.isLocalDevProfile && (Platform.isIOS || Platform.isAndroid)) ...[
                SizedBox(
                  width: double.infinity,
                  height: 56,
                  child: ElevatedButton(
                    onPressed: () {
                      OmiHaptics.selection();
                      provider.onAppleSignIn(widget.onSignIn);
                    },
                    style: ElevatedButton.styleFrom(
                      backgroundColor: OmiColors.accent,
                      foregroundColor: OmiColors.onAccent,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(28)),
                    ),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        const FaIcon(FontAwesomeIcons.apple, size: 24),
                        const SizedBox(width: 8),
                        Text(
                          context.l10n.signInWithApple,
                          style: const TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w600,
                            fontFamily: 'Manrope',
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 16),
              ],

              // Google sign in button
              if (!provider.isLocalDevProfile)
                SizedBox(
                  width: double.infinity,
                  height: 56,
                  child: ElevatedButton(
                    onPressed: () {
                      OmiHaptics.selection();
                      provider.onGoogleSignIn(widget.onSignIn);
                    },
                    style: ElevatedButton.styleFrom(
                      backgroundColor: OmiColors.accent,
                      foregroundColor: OmiColors.onAccent,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(28)),
                    ),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        const FaIcon(FontAwesomeIcons.google, size: 20),
                        const SizedBox(width: 8),
                        Text(
                          context.l10n.signInWithGoogle,
                          style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600, fontFamily: 'Manrope'),
                        ),
                      ],
                    ),
                  ),
                ),

              // Local development sign-in. Only rendered for a local_dev
              // build: community builds cannot complete a real OAuth flow,
              // because provider OAuth clients are bound to the official
              // bundle id and a community build is signed with a suffixed
              // one. Never shown in a production-family build.
              if (provider.isLocalDevProfile) ...[
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  height: 56,
                  child: OutlinedButton(
                    onPressed: () {
                      OmiHaptics.selection();
                      provider.onLocalDevSignIn(widget.onSignIn);
                    },
                    style: OutlinedButton.styleFrom(
                      foregroundColor: OmiColors.textPrimary,
                      side: BorderSide(color: OmiColors.textPrimary.withValues(alpha: 0.4)),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(28)),
                    ),
                    child: const Text(
                      'Sign in (local dev)',
                      style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, fontFamily: 'Manrope'),
                    ),
                  ),
                ),
              ],
              ],

              if (!provider.isSelfhostAuth) ...[
                const SizedBox(height: 24),

                // Privacy policy text (same as welcome page)
                RichText(
                  textAlign: TextAlign.center,
                  text: TextSpan(
                    style: TextStyle(
                      color: OmiColors.textPrimary.withValues(alpha: 0.6),
                      fontSize: 11,
                      fontFamily: 'Manrope',
                    ),
                    children: [
                      TextSpan(text: context.l10n.byContinuingAgree),
                      TextSpan(
                        text: context.l10n.privacyPolicy,
                        style: const TextStyle(decoration: TextDecoration.underline),
                        recognizer: TapGestureRecognizer()..onTap = provider.openPrivacyPolicy,
                      ),
                      const TextSpan(text: ' & '),
                      TextSpan(
                        text: context.l10n.termsOfUse,
                        style: const TextStyle(decoration: TextDecoration.underline),
                        recognizer: TapGestureRecognizer()..onTap = provider.openTermsOfService,
                      ),
                      const TextSpan(text: '.'),
                    ],
                  ),
                ),
              ] else ...[
                const SizedBox(height: 14),
                Text(
                  'NO CLOUD TELEMETRY · LOCAL AUTH',
                  textAlign: TextAlign.center,
                  style: OmiType.monoCaption.copyWith(color: OmiColors.textTertiary, letterSpacing: 0.9),
                ),
                const SizedBox(height: 8),
              ],
            ],
          ),
        );
      },
    );
  }

  Widget _buildSelfhostServerSection(AuthenticationProvider provider) {
    final currentUrl = (Env.apiBaseUrl ?? '').trim();
    final hostLabel = BackendUrlOverride.formatDisplayHost(currentUrl);
    final isHttps = currentUrl.toLowerCase().startsWith('https://');
    final probe = _serverProbe;

    if (!_editingServerUrl && currentUrl.isNotEmpty) {
      final statusColor = _probingServer
          ? OmiColors.gold
          : (probe?.healthy == true ? OmiColors.cyber : OmiColors.warning);
      final statusText = _probingServer
          ? 'CHECKING SERVER...'
          : (probe?.healthy == true
              ? '${isHttps ? 'HTTPS' : 'HTTP'} · ${probe!.latencyMs}ms'
              : (_serverError ?? 'Tap Change to check server'));

      return RemindGradientFrame(
        borderRadius: 14,
        strokeWidth: 1.0,
        child: Container(
          width: double.infinity,
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          color: OmiColors.surface2,
          child: Row(
            children: [
              Container(
                width: 8,
                height: 8,
                decoration: BoxDecoration(
                  color: statusColor,
                  shape: BoxShape.circle,
                  boxShadow: [BoxShadow(color: statusColor.withValues(alpha: 0.55), blurRadius: 6)],
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      hostLabel,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: OmiType.mono.copyWith(color: OmiColors.textPrimary, fontSize: 13),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      statusText,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: OmiType.monoCaption.copyWith(color: statusColor),
                    ),
                  ],
                ),
              ),
              TextButton(
                onPressed: provider.loading || _probingServer
                    ? null
                    : () => setState(() {
                          _editingServerUrl = true;
                          _serverError = null;
                        }),
                child: Text(
                  'CHANGE',
                  style: OmiType.monoCaption.copyWith(color: OmiColors.hermes, fontWeight: FontWeight.w600),
                ),
              ),
            ],
          ),
        ),
      );
    }

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: OmiColors.surface1,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: OmiColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          TextField(
            controller: _serverUrlController,
            keyboardType: TextInputType.url,
            autocorrect: false,
            textInputAction: TextInputAction.go,
            onSubmitted: (_) {
              if (!_probingServer && !provider.loading) {
                _probeAndApplyServer(_serverUrlController.text, persist: true);
              }
            },
            style: TextStyle(color: OmiColors.textPrimary, fontSize: 14),
            decoration: InputDecoration(
              labelText: 'Server URL',
              hintText: 'https://omi.example.com',
              filled: true,
              fillColor: OmiColors.surface2,
              isDense: true,
              border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
            ),
          ),
          if (_serverError != null) ...[
            const SizedBox(height: 8),
            Text(
              _serverError!,
              style: TextStyle(color: OmiColors.danger, fontSize: 12),
            ),
          ],
          const SizedBox(height: 8),
          Row(
            children: [
              if (currentUrl.isNotEmpty)
                TextButton(
                  onPressed: _probingServer
                      ? null
                      : () => setState(() {
                            _serverUrlController.text = currentUrl.replaceFirst(RegExp(r'/+$'), '');
                            _editingServerUrl = false;
                            _serverError = null;
                          }),
                  child: const Text('Cancel'),
                ),
              const Spacer(),
              FilledButton(
                onPressed: _probingServer || provider.loading
                    ? null
                    : () => _probeAndApplyServer(_serverUrlController.text, persist: true),
                child: _probingServer
                    ? const SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Text('Connect'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
