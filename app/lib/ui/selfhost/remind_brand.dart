import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/pages/settings/selfhost_server_page.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/ui/omi_tokens.dart';
import 'package:omi/utils/other/temp.dart';

class RemindBrandMark extends StatelessWidget {
  const RemindBrandMark({super.key, this.size = 56});

  final double size;

  @override
  Widget build(BuildContext context) {
    final radius = size * 0.24;
    return ClipRRect(
      borderRadius: BorderRadius.circular(radius),
      child: SizedBox(
        width: size,
        height: size,
        child: CustomPaint(painter: _RemindMarkPainter()),
      ),
    );
  }
}

class _RemindMarkPainter extends CustomPainter {
  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width;
    final h = size.height;
    final sx = w / 108.0;
    final sy = h / 108.0;
    Offset pt(double x, double y) => Offset(x * sx, y * sy);

    final rect = Offset.zero & size;
    canvas.drawRect(rect, Paint()..color = const Color(0xFF080716));

    final glowPaint = Paint()
      ..shader = const RadialGradient(
        center: Alignment(0, -0.08),
        radius: 0.62,
        colors: [
          Color(0x58E04F9E),
          Color(0x1FEA6A2A),
          Color(0x00080716),
        ],
        stops: [0.0, 0.58, 1.0],
      ).createShader(rect);
    canvas.drawRect(rect, glowPaint);

    final spokePaint = Paint()
      ..color = const Color(0x9E38E8FF)
      ..strokeWidth = 2.4 * sx
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;

    const spokes = [
      [54.0, 22.0, 54.0, 30.0],
      [82.0, 38.0, 75.0, 42.0],
      [82.0, 70.0, 75.0, 66.0],
      [54.0, 86.0, 54.0, 78.0],
      [26.0, 70.0, 33.0, 66.0],
      [26.0, 38.0, 33.0, 42.0],
    ];
    for (final s in spokes) {
      canvas.drawLine(pt(s[0], s[1]), pt(s[2], s[3]), spokePaint);
    }

    final hexPath = Path()
      ..moveTo(54 * sx, 30 * sy)
      ..lineTo(75 * sx, 42 * sy)
      ..lineTo(75 * sx, 66 * sy)
      ..lineTo(54 * sx, 78 * sy)
      ..lineTo(33 * sx, 66 * sy)
      ..lineTo(33 * sx, 42 * sy)
      ..close();

    final hexPaint = Paint()
      ..shader = const LinearGradient(
        begin: Alignment.topLeft,
        end: Alignment.bottomRight,
        colors: [Color(0xFFEA6A2A), Color(0xFFE04F9E), Color(0xFF38E8FF)],
        stops: [0.0, 0.55, 1.0],
      ).createShader(rect)
      ..strokeWidth = 3.8 * sx
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    canvas.drawPath(hexPath, hexPaint);

    final arcRect = Rect.fromCenter(center: pt(54, 54), width: 22 * sx, height: 22 * sy);
    final arcPaint = Paint()
      ..color = const Color(0xFFEA6A2A)
      ..strokeWidth = 2.8 * sx
      ..strokeCap = StrokeCap.round
      ..style = PaintingStyle.stroke;
    canvas.drawArc(arcRect, math.pi, math.pi, false, arcPaint);

    final horizonPaint = Paint()
      ..color = const Color(0xBF38E8FF)
      ..strokeWidth = 2.1 * sx
      ..strokeCap = StrokeCap.round;
    canvas.drawLine(pt(40, 61), pt(68, 61), horizonPaint);

    canvas.drawCircle(pt(54, 54), 5.4 * sx, Paint()..color = const Color(0xFFEA6A2A));

    final pinPaint = Paint()..color = const Color(0xFF38E8FF);
    const pins = [
      [54.0, 20.0],
      [84.0, 37.0],
      [84.0, 71.0],
      [54.0, 88.0],
      [24.0, 71.0],
      [24.0, 37.0],
    ];
    for (final p in pins) {
      canvas.drawCircle(pt(p[0], p[1]), 2.6 * sx, pinPaint);
    }
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class RemindGradientFrame extends StatelessWidget {
  const RemindGradientFrame({
    super.key,
    required this.child,
    this.borderRadius = OmiRadius.lg,
    this.strokeWidth = 1.1,
  });

  final Widget child;
  final double borderRadius;
  final double strokeWidth;

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    return Container(
      padding: EdgeInsets.all(strokeWidth),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(borderRadius),
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: isLight
              ? const [Color(0x99D95920), Color(0x52B8337B), Color(0x850C8AA6)]
              : const [Color(0xBFEA6A2A), Color(0x73E04F9E), Color(0xAD38E8FF)],
          stops: const [0.0, 0.5, 1.0],
        ),
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(math.max(0, borderRadius - strokeWidth)),
        child: child,
      ),
    );
  }
}

class RemindHorizonBackdrop extends StatelessWidget {
  const RemindHorizonBackdrop({super.key, this.showGrid = true});

  final bool showGrid;

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    return IgnorePointer(
      child: Stack(
        fit: StackFit.expand,
        children: [
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topCenter,
                end: Alignment.bottomCenter,
                colors: isLight
                    ? const [Color(0xFFECE2F4), Color(0xFFF4E6EC), Color(0xFFF5F1F6)]
                    : const [Color(0xFF0D0B26), Color(0xFF241445), Color(0xFF6D265B), Color(0xFF080716)],
                stops: isLight ? const [0.0, 0.48, 1.0] : const [0.0, 0.34, 0.56, 0.88],
              ),
            ),
          ),
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: RadialGradient(
                center: const Alignment(0.0, -0.22),
                radius: 0.85,
                colors: isLight
                    ? const [Color(0x38EA6A2A), Color(0x00F5F1F6)]
                    : const [Color(0x47EA6A2A), Color(0x00080716)],
              ),
            ),
          ),
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: RadialGradient(
                center: const Alignment(0.75, -0.65),
                radius: 0.72,
                colors: isLight
                    ? const [Color(0x28B8337B), Color(0x00F5F1F6)]
                    : const [Color(0x3DE04F9E), Color(0x00080716)],
              ),
            ),
          ),
          if (showGrid)
            Positioned(
              top: 0,
              left: 0,
              right: 0,
              height: 280,
              child: CustomPaint(
                painter: _CyberGridPainter(
                  color: isLight ? const Color(0x18B8337B) : const Color(0x2438E8FF),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class RemindTopSheen extends StatelessWidget {
  const RemindTopSheen({super.key});

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    return IgnorePointer(
      child: Stack(
        fit: StackFit.expand,
        children: [
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topCenter,
                end: Alignment.bottomCenter,
                colors: isLight
                    ? const [Color(0xFFE8DBF5), Color(0xFFF3E4EE), Color(0x00F5F1F6)]
                    : const [Color(0xFF281452), Color(0xAA4D1B54), Color(0x000A071D)],
                stops: const [0.0, 0.45, 1.0],
              ),
            ),
          ),
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: RadialGradient(
                center: const Alignment(-0.75, -0.85),
                radius: 1.1,
                colors: isLight
                    ? const [Color(0x2ED95920), Color(0x00F5F1F6)]
                    : const [Color(0x5CEa6A2A), Color(0x000A071D)],
              ),
            ),
          ),
          DecoratedBox(
            decoration: BoxDecoration(
              gradient: RadialGradient(
                center: const Alignment(0.85, -0.8),
                radius: 1.0,
                colors: isLight
                    ? const [Color(0x280C8AA6), Color(0x00F5F1F6)]
                    : const [Color(0x4A38E8FF), Color(0x000A071D)],
              ),
            ),
          ),
          CustomPaint(
            painter: _CyberGridPainter(
              color: isLight ? const Color(0x160C8AA6) : const Color(0x2E38E8FF),
            ),
          ),
        ],
      ),
    );
  }
}

class _CyberGridPainter extends CustomPainter {
  const _CyberGridPainter({required this.color});

  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    const step = 28.0;
    final paint = Paint()
      ..strokeWidth = 0.8
      ..style = PaintingStyle.stroke;

    for (double y = 0; y < size.height; y += step) {
      final fade = (1.0 - (y / size.height)).clamp(0.0, 1.0);
      paint.color = color.withValues(alpha: color.a * fade * fade);
      canvas.drawLine(Offset(0, y), Offset(size.width, y), paint);
    }

    final verticalShader = LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      colors: [color, color.withValues(alpha: 0)],
    ).createShader(Offset.zero & size);
    final vPaint = Paint()
      ..shader = verticalShader
      ..strokeWidth = 0.8;
    for (double x = 0; x < size.width; x += step) {
      canvas.drawLine(Offset(x, 0), Offset(x, size.height), vPaint);
    }
  }

  @override
  bool shouldRepaint(covariant _CyberGridPainter oldDelegate) => oldDelegate.color != color;
}

class RemindServerStatusPill extends StatefulWidget {
  const RemindServerStatusPill({super.key});

  @override
  State<RemindServerStatusPill> createState() => _RemindServerStatusPillState();
}

class _RemindServerStatusPillState extends State<RemindServerStatusPill> {
  SelfhostServerProbe? _probe;
  bool _probing = false;

  @override
  void initState() {
    super.initState();
    unawaited(_refresh());
  }

  Future<void> _refresh() async {
    final url = (Env.apiBaseUrl ?? '').trim();
    if (url.isEmpty || _probing) return;
    setState(() => _probing = true);
    try {
      final res = await AuthService.instance.probeSelfhostServer(url);
      if (mounted) {
        setState(() {
          _probe = res;
          _probing = false;
        });
      }
    } catch (_) {
      if (mounted) setState(() => _probing = false);
    }
  }

  String _shortHost(String host) {
    if (host.isEmpty) return 'no server';
    final first = host.split('.').first;
    if (first.length >= 4 && first.length <= 14) return first;
    return host.length > 14 ? '${host.substring(0, 13)}…' : host;
  }

  @override
  Widget build(BuildContext context) {
    final brightness = Theme.of(context).brightness;
    final isLight = brightness == Brightness.light;
    final palette = OmiColors.forBrightness(brightness);
    final cyber = isLight ? const Color(0xFF0C8AA6) : const Color(0xFF38E8FF);
    final hermes = isLight ? const Color(0xFFD95920) : const Color(0xFFEA6A2A);
    final gold = isLight ? const Color(0xFFC47A1E) : const Color(0xFFF2B866);
    final host = BackendUrlOverride.formatDisplayHost(Env.apiBaseUrl);
    final probe = _probe;
    final healthy = probe?.healthy ?? true;
    final dotColor = _probing
        ? gold
        : (host.isEmpty ? palette.warning : (healthy ? cyber : palette.danger));

    return GestureDetector(
      key: const ValueKey('home_server_status_pill'),
      onTap: () async {
        OmiHaptics.selection();
        await routeToPage(context, const SelfhostServerPage());
        if (mounted) unawaited(_refresh());
      },
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
        decoration: BoxDecoration(
          color: palette.surface1,
          borderRadius: OmiRadius.pillAll,
          border: Border.all(color: dotColor.withValues(alpha: 0.42)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(
                color: dotColor,
                shape: BoxShape.circle,
                boxShadow: [BoxShadow(color: dotColor.withValues(alpha: 0.55), blurRadius: 6)],
              ),
            ),
            const SizedBox(width: 6),
            Text(
              _shortHost(host),
              style: OmiType.monoCaption.copyWith(color: palette.textPrimary, letterSpacing: 0.3),
            ),
            if (probe != null && probe.healthy) ...[
              const SizedBox(width: 5),
              Text(
                '${probe.latencyMs}ms',
                style: OmiType.monoCaption.copyWith(color: hermes, letterSpacing: 0.2),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
