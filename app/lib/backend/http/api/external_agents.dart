import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import 'package:omi/backend/http/shared.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/env/env.dart';

class ExternalAgentApiException implements Exception {
  const ExternalAgentApiException(this.message, {this.statusCode});

  final String message;
  final int? statusCode;

  @override
  String toString() => message;
}

class ExternalAgentsApi {
  static String get _baseUrl => '${Env.apiBaseUrl}v1/external-agents';

  static Future<List<ExternalAgent>> listAgents({bool refresh = false}) async {
    final response = await makeApiCall(
      url: '$_baseUrl?refresh=$refresh',
      headers: const {},
      body: '',
      method: 'GET',
      timeout: const Duration(seconds: 15),
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not reach server');
    }
    if (response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is List) {
        return decoded
            .whereType<Map<String, dynamic>>()
            .map(ExternalAgent.fromJson)
            .where((a) => a.id.isNotEmpty)
            .toList();
      }
      return const [];
    }
    throw ExternalAgentApiException(_extractError(response, 'Failed to load agents'), statusCode: response.statusCode);
  }

  static Future<ExternalAgent> createAgent(ExternalAgentCreatePayload payload) async {
    final response = await makeApiCall(
      url: _baseUrl,
      headers: const {},
      body: jsonEncode(payload.toJson()),
      method: 'POST',
      timeout: const Duration(seconds: 20),
      retries: 0,
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not reach server');
    }
    if (response.statusCode == 201 || response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
      return ExternalAgent.fromJson(decoded);
    }
    throw ExternalAgentApiException(_extractError(response, 'Failed to add agent'), statusCode: response.statusCode);
  }

  static Future<ExternalAgent> updateAgent(String agentId, ExternalAgentUpdatePayload payload) async {
    final encodedId = Uri.encodeComponent(agentId);
    final response = await makeApiCall(
      url: '$_baseUrl/$encodedId',
      headers: const {},
      body: jsonEncode(payload.toJson()),
      method: 'PATCH',
      timeout: const Duration(seconds: 20),
      retries: 0,
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not reach server');
    }
    if (response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
      return ExternalAgent.fromJson(decoded);
    }
    throw ExternalAgentApiException(_extractError(response, 'Failed to update agent'), statusCode: response.statusCode);
  }

  static Future<void> deleteAgent(String agentId) async {
    final encodedId = Uri.encodeComponent(agentId);
    final response = await makeApiCall(
      url: '$_baseUrl/$encodedId',
      headers: const {},
      body: '',
      method: 'DELETE',
      timeout: const Duration(seconds: 15),
      retries: 0,
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not reach server');
    }
    if (response.statusCode == 204 || response.statusCode == 200) {
      return;
    }
    throw ExternalAgentApiException(_extractError(response, 'Failed to delete agent'), statusCode: response.statusCode);
  }

  static Future<ExternalAgentTestResult> testAgent(String agentId) async {
    final encodedId = Uri.encodeComponent(agentId);
    final response = await makeApiCall(
      url: '$_baseUrl/$encodedId/test',
      headers: const {},
      body: '{}',
      method: 'POST',
      timeout: const Duration(seconds: 20),
      retries: 0,
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not reach server');
    }
    if (response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
      return ExternalAgentTestResult.fromJson(decoded);
    }
    throw ExternalAgentApiException(_extractError(response, 'Failed to test agent'), statusCode: response.statusCode);
  }

  static Future<void> warmAgent(String agentId) async {
    final encodedId = Uri.encodeComponent(agentId);
    try {
      await makeApiCall(
        url: '$_baseUrl/$encodedId/warm',
        headers: const {},
        body: '{}',
        method: 'POST',
        timeout: const Duration(seconds: 5),
        retries: 0,
      );
    } catch (_) {}
  }

  static Stream<ExternalAgentVoiceTurnEvent> sendVoiceTurnStream({
    required String agentId,
    required Uint8List wavBytes,
    String? chatSessionId,
    http.Client? client,
  }) async* {
    final encodedId = Uri.encodeComponent(agentId);
    final params = <String, String>{
      'stream': 'true',
      'stream_audio': 'true',
      'include_audio': 'true',
      'response_format': 'mp3',
      'source_device': 'phone',
      if (chatSessionId != null && chatSessionId.trim().isNotEmpty) 'chat_session_id': chatSessionId.trim(),
    };
    final uri = Uri.parse('$_baseUrl/$encodedId/voice-turn').replace(queryParameters: params);
    final authHeader = await getAuthHeader();
    final request = http.MultipartRequest('POST', uri)
      ..headers['Authorization'] = authHeader
      ..headers['Accept'] = 'text/event-stream, application/json'
      ..files.add(
        http.MultipartFile.fromBytes(
          'file',
          wavBytes,
          filename: 'voice_turn.wav',
        ),
      );

    final ownedClient = client == null;
    final httpClient = client ?? http.Client();
    try {
      final streamed = await httpClient.send(request).timeout(const Duration(seconds: 60));
      if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
        final body = await streamed.stream.bytesToString();
        throw ExternalAgentApiException(
          _extractErrorFromRaw(body, streamed.statusCode, 'Voice turn failed'),
          statusCode: streamed.statusCode,
        );
      }

      final ct = (streamed.headers['content-type'] ?? '').toLowerCase();
      if (!ct.contains('text/event-stream')) {
        final body = await streamed.stream.bytesToString();
        final decoded = jsonDecode(body);
        if (decoded is Map<String, dynamic>) {
          yield _parseDoneFrame(decoded, eventType: 'done');
        }
        return;
      }

      var currentEvent = 'message';
      final dataLines = <String>[];

      ExternalAgentVoiceTurnEvent? flushFrame() {
        if (dataLines.isEmpty) return null;
        final raw = dataLines.join('\n').trim();
        dataLines.clear();
        final ev = currentEvent;
        currentEvent = 'message';
        if (raw.isEmpty) return null;
        try {
          final decoded = jsonDecode(raw);
          if (decoded is! Map<String, dynamic>) return null;
          return _parseSseFrame(ev, decoded);
        } catch (_) {
          return null;
        }
      }

      await for (final line in streamed.stream.transform(utf8.decoder).transform(const LineSplitter())) {
        if (line.isEmpty) {
          final parsed = flushFrame();
          if (parsed != null) yield parsed;
        } else if (line.startsWith('event:')) {
          currentEvent = line.substring(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.add(line.substring(5).trim());
        }
      }
      final tail = flushFrame();
      if (tail != null) yield tail;
    } finally {
      if (ownedClient) {
        httpClient.close();
      }
    }
  }

  static final RegExp _voiceAudioPathRegex = RegExp(
    r'^/v1/external-agents/[A-Za-z0-9_-]{1,80}/voice-audio/[A-Za-z0-9_-]{1,80}$',
  );

  static String resolveSafeVoiceAudioUrl(String audioUrl, {String? apiBaseUrl}) {
    final trimmed = audioUrl.trim();
    final rawBase = (apiBaseUrl ?? Env.apiBaseUrl ?? '').trim();
    if (rawBase.isEmpty) {
      throw const ExternalAgentApiException('API base URL is not configured');
    }
    final base = Uri.parse(rawBase);
    if (trimmed.startsWith('/')) {
      if (!_voiceAudioPathRegex.hasMatch(trimmed)) {
        throw const ExternalAgentApiException('Invalid voice audio path');
      }
      final baseStr = base.toString();
      return '${baseStr.endsWith('/') ? baseStr : '$baseStr/'}${trimmed.substring(1)}';
    }
    final parsed = Uri.tryParse(trimmed);
    if (parsed == null || !parsed.hasScheme) {
      throw const ExternalAgentApiException('Invalid voice audio URL');
    }
    final sameScheme = parsed.scheme.toLowerCase() == base.scheme.toLowerCase();
    final sameHost = parsed.host.toLowerCase() == base.host.toLowerCase();
    final samePort = parsed.port == base.port;
    if (!sameScheme || !sameHost || !samePort || !_voiceAudioPathRegex.hasMatch(parsed.path)) {
      throw const ExternalAgentApiException('Refused cross-origin voice audio URL');
    }
    return parsed.toString();
  }

  static Future<Uint8List> fetchVoiceAudioBytes(String audioUrl) async {
    final fullUrl = resolveSafeVoiceAudioUrl(audioUrl);
    final response = await makeApiCall(
      url: fullUrl,
      headers: const {},
      body: '',
      method: 'GET',
      timeout: const Duration(seconds: 30),
    );
    if (response == null) {
      throw const ExternalAgentApiException('Could not download reply audio');
    }
    if (response.statusCode == 200 && response.bodyBytes.isNotEmpty) {
      return response.bodyBytes;
    }
    throw ExternalAgentApiException(
      _extractError(response, 'Failed to fetch voice audio'),
      statusCode: response.statusCode,
    );
  }

  static Future<List<ExternalAgentRing>> listPendingRings() async {
    final response = await makeApiCall(
      url: '${Env.apiBaseUrl}v1/agent-rings?status=pending',
      headers: const {},
      body: '',
      method: 'GET',
      timeout: const Duration(seconds: 15),
    );
    if (response == null || response.statusCode != 200) {
      return const [];
    }
    final decoded = jsonDecode(utf8.decode(response.bodyBytes));
    if (decoded is List) {
      return decoded
          .whereType<Map<String, dynamic>>()
          .map(ExternalAgentRing.fromJson)
          .where((r) => r.id.isNotEmpty)
          .toList();
    }
    return const [];
  }

  static Future<void> ackRing(String ringId, {bool dismiss = false}) async {
    final encodedId = Uri.encodeComponent(ringId);
    await makeApiCall(
      url: '${Env.apiBaseUrl}v1/agent-rings/$encodedId/ack',
      headers: const {},
      body: jsonEncode({'status': dismiss ? 'dismissed' : 'acked'}),
      method: 'POST',
      timeout: const Duration(seconds: 15),
      retries: 0,
    );
  }

  static ExternalAgentVoiceTurnEvent? _parseSseFrame(String eventType, Map<String, dynamic> data) {
    switch (eventType) {
      case 'transcript':
        return ExternalAgentVoiceTurnEvent(
          type: 'transcript',
          transcript: data['transcript'] as String?,
          chatSessionId: data['chat_session_id'] as String?,
        );
      case 'status':
        return ExternalAgentVoiceTurnEvent(
          type: 'status',
          statusText: data['text'] as String?,
        );
      case 'tool':
        final text = (data['text'] as String?)?.trim();
        final toolName = (data['tool_name'] as String?)?.trim();
        return ExternalAgentVoiceTurnEvent(
          type: 'tool',
          statusText: (text != null && text.isNotEmpty)
              ? text
              : (toolName != null && toolName.isNotEmpty ? 'Running $toolName...' : 'Working...'),
        );
      case 'delta':
        return ExternalAgentVoiceTurnEvent(
          type: 'delta',
          deltaText: data['text'] as String?,
        );
      case 'audio_chunk':
        return ExternalAgentVoiceTurnEvent(
          type: 'audio_chunk',
          chunkIndex: (data['chunk_index'] as num?)?.toInt(),
          chunkText: data['text'] as String?,
          audioUrl: data['audio_url'] as String?,
          audioBytes: _decodeAudioBase64(data['audio_base64']),
          audioContentType: data['audio_content_type'] as String?,
          isFinalChunk: data['final'] == true,
        );
      case 'audio':
        return ExternalAgentVoiceTurnEvent(
          type: 'audio',
          audioUrl: data['audio_url'] as String?,
          audioBytes: _decodeAudioBase64(data['audio_base64']),
          audioContentType: data['audio_content_type'] as String?,
        );
      case 'delegated':
      case 'done':
        return _parseDoneFrame(data, eventType: eventType);
      case 'error':
        return ExternalAgentVoiceTurnEvent(
          type: 'error',
          error: (data['message'] as String?) ?? (data['error'] as String?) ?? 'Voice turn failed',
        );
      default:
        return null;
    }
  }

  static ExternalAgentVoiceTurnEvent _parseDoneFrame(Map<String, dynamic> data, {required String eventType}) {
    return ExternalAgentVoiceTurnEvent(
      type: eventType,
      transcript: data['transcript'] as String?,
      replyText: data['reply_text'] as String?,
      audioUrl: data['audio_url'] as String?,
      audioBytes: _decodeAudioBase64(data['audio_base64']),
      audioContentType: data['audio_content_type'] as String?,
      streamedAudioChunks: (data['streamed_audio_chunks'] as num?)?.toInt() ?? 0,
      chatSessionId: data['chat_session_id'] as String?,
      delegated: data['delegated'] as bool? ?? (eventType == 'delegated'),
      jobId: data['job_id'] as String?,
      routingMode: data['routing_mode'] as String?,
    );
  }

  static Uint8List? _decodeAudioBase64(Object? raw) {
    if (raw is! String || raw.trim().isEmpty) return null;
    try {
      final bytes = base64Decode(raw.trim());
      return bytes.isEmpty ? null : bytes;
    } catch (_) {
      return null;
    }
  }

  static String _extractErrorFromRaw(String body, int statusCode, String fallback) {
    try {
      final decoded = jsonDecode(body);
      if (decoded is Map<String, dynamic>) {
        final detail = decoded['detail'];
        if (detail is String && detail.trim().isNotEmpty) {
          return detail.trim();
        }
      }
    } catch (_) {}
    return '$fallback (HTTP $statusCode)';
  }

  static String _extractError(http.Response response, String fallback) {
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map<String, dynamic>) {
        final detail = decoded['detail'];
        if (detail is String && detail.trim().isNotEmpty) {
          return detail.trim();
        }
        if (detail is List && detail.isNotEmpty) {
          final first = detail.first;
          if (first is Map<String, dynamic>) {
            final msg = first['msg'];
            if (msg is String && msg.trim().isNotEmpty) {
              return msg.trim();
            }
          }
        }
      }
    } catch (_) {}
    return '$fallback (HTTP ${response.statusCode})';
  }
}
