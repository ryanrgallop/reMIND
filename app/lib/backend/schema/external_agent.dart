import 'package:flutter/foundation.dart';

const String kBuiltinExternalAgentSelector = 'builtin';

enum ExternalAgentAdapter {
  openai('openai', 'OpenAI-compatible'),
  remindAgent('remind_agent', 'reMIND Agent');

  const ExternalAgentAdapter(this.wireValue, this.label);

  final String wireValue;
  final String label;

  static ExternalAgentAdapter fromWire(String? raw) {
    final normalized = (raw ?? '').trim().toLowerCase().replaceAll('-', '_');
    return switch (normalized) {
      'remind_agent' => ExternalAgentAdapter.remindAgent,
      _ => ExternalAgentAdapter.openai,
    };
  }
}

enum ExternalAgentThreadMode {
  main('main', 'Main', 'Reuse one continuous thread for this agent across phone and watch.'),
  dedicated('dedicated', 'Dedicated', 'Keep a separate agent thread per reMIND chat session.'),
  fresh('new', 'New', 'Start a fresh thread on each turn.');

  const ExternalAgentThreadMode(this.wireValue, this.label, this.description);

  final String wireValue;
  final String label;
  final String description;

  static ExternalAgentThreadMode fromWire(String? raw) {
    final normalized = (raw ?? '').trim().toLowerCase();
    return switch (normalized) {
      'dedicated' => ExternalAgentThreadMode.dedicated,
      'new' => ExternalAgentThreadMode.fresh,
      _ => ExternalAgentThreadMode.main,
    };
  }
}

String? validateExternalAgentUrl(String? raw, {required String fieldLabel, bool requiredField = true}) {
  final cleaned = (raw ?? '').trim();
  if (cleaned.isEmpty) {
    return requiredField ? '$fieldLabel is required' : null;
  }
  final uri = Uri.tryParse(cleaned);
  if (uri == null || !uri.hasScheme || (uri.scheme != 'http' && uri.scheme != 'https')) {
    return '$fieldLabel must start with http:// or https://';
  }
  if (uri.host.isEmpty) {
    return '$fieldLabel must include a hostname';
  }
  if (uri.userInfo.isNotEmpty) {
    return '$fieldLabel must not contain embedded credentials';
  }
  return null;
}

@immutable
class ExternalAgentDiscoveredMetadata {
  const ExternalAgentDiscoveredMetadata({
    this.chat = true,
    this.streaming = true,
    this.nativeTts = false,
    this.threads = false,
    this.approvals = false,
    this.displayName,
    this.avatarUrl,
    this.voiceId,
    this.features = const ['chat'],
    this.source = 'default',
    this.reachable,
    this.discoveredAt,
    this.error,
  });

  final bool chat;
  final bool streaming;
  final bool nativeTts;
  final bool threads;
  final bool approvals;
  final String? displayName;
  final String? avatarUrl;
  final String? voiceId;
  final List<String> features;
  final String source;
  final bool? reachable;
  final DateTime? discoveredAt;
  final String? error;

  factory ExternalAgentDiscoveredMetadata.fromJson(Map<String, dynamic>? json) {
    if (json == null) return const ExternalAgentDiscoveredMetadata();
    final rawFeatures = json['features'];
    final features = rawFeatures is List
        ? rawFeatures.whereType<String>().where((f) => f.trim().isNotEmpty).toList()
        : const <String>['chat'];
    final rawDiscoveredAt = json['discovered_at'];
    return ExternalAgentDiscoveredMetadata(
      chat: json['chat'] as bool? ?? true,
      streaming: json['streaming'] as bool? ?? true,
      nativeTts: json['native_tts'] as bool? ?? false,
      threads: json['threads'] as bool? ?? false,
      approvals: json['approvals'] as bool? ?? false,
      displayName: _nonEmptyString(json['display_name']),
      avatarUrl: _nonEmptyString(json['avatar_url']),
      voiceId: _nonEmptyString(json['voice_id']),
      features: features.isEmpty ? const ['chat'] : features,
      source: _nonEmptyString(json['source']) ?? 'default',
      reachable: json['reachable'] as bool?,
      discoveredAt: rawDiscoveredAt is String ? DateTime.tryParse(rawDiscoveredAt) : null,
      error: _nonEmptyString(json['error']),
    );
  }

  Map<String, dynamic> toJson() => {
        'chat': chat,
        'streaming': streaming,
        'native_tts': nativeTts,
        'threads': threads,
        'approvals': approvals,
        'display_name': displayName,
        'avatar_url': avatarUrl,
        'voice_id': voiceId,
        'features': features,
        'source': source,
        'reachable': reachable,
        'discovered_at': discoveredAt?.toIso8601String(),
        'error': error,
      };
}

@immutable
class ExternalAgent {
  static const String builtInRemindId = 'builtin-remind';

  static const ExternalAgent builtInRemind = ExternalAgent(
    id: builtInRemindId,
    name: 'reMIND',
    adapter: ExternalAgentAdapter.remindAgent,
    endpointUrl: '',
  );

  const ExternalAgent({
    required this.id,
    required this.name,
    required this.adapter,
    required this.endpointUrl,
    this.hasAuthHeader = false,
    this.model,
    this.isDefault = false,
    this.threadMode = ExternalAgentThreadMode.main,
    this.avatarOverrideUrl,
    this.voiceOverrideId,
    this.effectiveAvatarUrl,
    this.avatarThumbnailPath,
    this.effectiveVoiceId,
    this.discovered = const ExternalAgentDiscoveredMetadata(),
    this.createdAt,
    this.updatedAt,
  });

  final String id;
  final String name;
  final ExternalAgentAdapter adapter;
  final String endpointUrl;
  final bool hasAuthHeader;
  final String? model;
  final bool isDefault;
  final ExternalAgentThreadMode threadMode;
  final String? avatarOverrideUrl;
  final String? voiceOverrideId;
  final String? effectiveAvatarUrl;
  final String? avatarThumbnailPath;
  final String? effectiveVoiceId;
  final ExternalAgentDiscoveredMetadata discovered;
  final DateTime? createdAt;
  final DateTime? updatedAt;

  String get displayName => name.trim().isNotEmpty ? name.trim() : (discovered.displayName ?? 'Agent');

  bool get isBuiltInRemind => id == builtInRemindId;

  String get initials {
    final words = displayName.split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
    if (words.isEmpty) return 'A';
    if (words.length == 1) {
      final word = words.first;
      return word.length >= 2 ? word.substring(0, 2).toUpperCase() : word.toUpperCase();
    }
    return '${words[0][0]}${words[1][0]}'.toUpperCase();
  }

  String? resolvedAvatarUrl(String? apiBaseUrl) {
    final thumb = avatarThumbnailPath?.trim();
    if (thumb != null && thumb.isNotEmpty) {
      if (thumb.startsWith('http://') || thumb.startsWith('https://')) {
        return thumb;
      }
      final base = (apiBaseUrl ?? '').trim();
      if (base.isNotEmpty) {
        final normalizedBase = base.endsWith('/') ? base.substring(0, base.length - 1) : base;
        final normalizedThumb = thumb.startsWith('/') ? thumb : '/$thumb';
        return '$normalizedBase$normalizedThumb';
      }
    }
    final direct = (effectiveAvatarUrl ?? avatarOverrideUrl ?? discovered.avatarUrl)?.trim();
    if (direct != null && (direct.startsWith('http://') || direct.startsWith('https://'))) {
      return direct;
    }
    return null;
  }

  bool usesBackendAvatarProxy(String? apiBaseUrl) {
    final thumb = avatarThumbnailPath?.trim();
    if (thumb == null || thumb.isEmpty) return false;
    return resolvedAvatarUrl(apiBaseUrl) != null;
  }

  ExternalAgent copyWith({
    String? name,
    ExternalAgentAdapter? adapter,
    String? endpointUrl,
    bool? hasAuthHeader,
    String? model,
    bool? isDefault,
    ExternalAgentThreadMode? threadMode,
    String? avatarOverrideUrl,
    String? voiceOverrideId,
    String? effectiveAvatarUrl,
    String? avatarThumbnailPath,
    String? effectiveVoiceId,
    ExternalAgentDiscoveredMetadata? discovered,
    DateTime? createdAt,
    DateTime? updatedAt,
  }) {
    return ExternalAgent(
      id: id,
      name: name ?? this.name,
      adapter: adapter ?? this.adapter,
      endpointUrl: endpointUrl ?? this.endpointUrl,
      hasAuthHeader: hasAuthHeader ?? this.hasAuthHeader,
      model: model ?? this.model,
      isDefault: isDefault ?? this.isDefault,
      threadMode: threadMode ?? this.threadMode,
      avatarOverrideUrl: avatarOverrideUrl ?? this.avatarOverrideUrl,
      voiceOverrideId: voiceOverrideId ?? this.voiceOverrideId,
      effectiveAvatarUrl: effectiveAvatarUrl ?? this.effectiveAvatarUrl,
      avatarThumbnailPath: avatarThumbnailPath ?? this.avatarThumbnailPath,
      effectiveVoiceId: effectiveVoiceId ?? this.effectiveVoiceId,
      discovered: discovered ?? this.discovered,
      createdAt: createdAt ?? this.createdAt,
      updatedAt: updatedAt ?? this.updatedAt,
    );
  }

  factory ExternalAgent.fromJson(Map<String, dynamic> json) {
    final rawCreated = json['created_at'];
    final rawUpdated = json['updated_at'];
    return ExternalAgent(
      id: (json['id'] as String? ?? '').trim(),
      name: (json['name'] as String? ?? '').trim(),
      adapter: ExternalAgentAdapter.fromWire(json['adapter'] as String?),
      endpointUrl: (json['endpoint_url'] as String? ?? '').trim(),
      hasAuthHeader: json['has_auth_header'] as bool? ?? false,
      model: _nonEmptyString(json['model']),
      isDefault: json['is_default'] as bool? ?? false,
      threadMode: ExternalAgentThreadMode.fromWire(json['thread_mode'] as String?),
      avatarOverrideUrl: _nonEmptyString(json['avatar_override_url']),
      voiceOverrideId: _nonEmptyString(json['voice_override_id']),
      effectiveAvatarUrl: _nonEmptyString(json['effective_avatar_url']),
      avatarThumbnailPath: _nonEmptyString(json['avatar_thumbnail_path']),
      effectiveVoiceId: _nonEmptyString(json['effective_voice_id']),
      discovered: ExternalAgentDiscoveredMetadata.fromJson(
        json['discovered'] is Map<String, dynamic> ? json['discovered'] as Map<String, dynamic> : null,
      ),
      createdAt: rawCreated is String ? DateTime.tryParse(rawCreated) : null,
      updatedAt: rawUpdated is String ? DateTime.tryParse(rawUpdated) : null,
    );
  }
}

@immutable
class ExternalAgentTestResult {
  const ExternalAgentTestResult({
    required this.agentId,
    required this.adapter,
    required this.ok,
    this.statusCode,
    required this.latencyMs,
    required this.probeUrl,
    required this.discovered,
    required this.features,
    this.error,
  });

  final String agentId;
  final ExternalAgentAdapter adapter;
  final bool ok;
  final int? statusCode;
  final int latencyMs;
  final String probeUrl;
  final ExternalAgentDiscoveredMetadata discovered;
  final List<String> features;
  final String? error;

  factory ExternalAgentTestResult.fromJson(Map<String, dynamic> json) {
    final rawFeatures = json['features'];
    final features = rawFeatures is List
        ? rawFeatures.whereType<String>().where((f) => f.trim().isNotEmpty).toList()
        : const <String>[];
    return ExternalAgentTestResult(
      agentId: (json['agent_id'] as String? ?? '').trim(),
      adapter: ExternalAgentAdapter.fromWire(json['adapter'] as String?),
      ok: json['ok'] as bool? ?? false,
      statusCode: json['status_code'] is num ? (json['status_code'] as num).toInt() : null,
      latencyMs: json['latency_ms'] is num ? (json['latency_ms'] as num).toInt() : 0,
      probeUrl: (json['probe_url'] as String? ?? '').trim(),
      discovered: ExternalAgentDiscoveredMetadata.fromJson(
        json['discovered'] is Map<String, dynamic> ? json['discovered'] as Map<String, dynamic> : null,
      ),
      features: features,
      error: _nonEmptyString(json['error']),
    );
  }
}

@immutable
class ExternalAgentCreatePayload {
  const ExternalAgentCreatePayload({
    required this.name,
    required this.adapter,
    required this.endpointUrl,
    this.authHeader,
    this.model,
    this.isDefault = false,
    this.threadMode = ExternalAgentThreadMode.main,
    this.avatarOverrideUrl,
    this.voiceOverrideId,
  });

  final String name;
  final ExternalAgentAdapter adapter;
  final String endpointUrl;
  final String? authHeader;
  final String? model;
  final bool isDefault;
  final ExternalAgentThreadMode threadMode;
  final String? avatarOverrideUrl;
  final String? voiceOverrideId;

  Map<String, dynamic> toJson() => {
        'name': name.trim(),
        'adapter': adapter.wireValue,
        'endpoint_url': endpointUrl.trim(),
        if (_nonEmptyString(authHeader) != null) 'auth_header': authHeader!.trim(),
        if (_nonEmptyString(model) != null) 'model': model!.trim(),
        'is_default': isDefault,
        'thread_mode': threadMode.wireValue,
        if (_nonEmptyString(avatarOverrideUrl) != null) 'avatar_override_url': avatarOverrideUrl!.trim(),
        if (_nonEmptyString(voiceOverrideId) != null) 'voice_override_id': voiceOverrideId!.trim(),
      };
}

@immutable
class ExternalAgentUpdatePayload {
  const ExternalAgentUpdatePayload({
    this.name,
    this.adapter,
    this.endpointUrl,
    this.authHeader,
    this.clearAuthHeader = false,
    this.model,
    this.includeModel = false,
    this.isDefault,
    this.threadMode,
    this.avatarOverrideUrl,
    this.includeAvatarOverrideUrl = false,
    this.voiceOverrideId,
    this.includeVoiceOverrideId = false,
  });

  final String? name;
  final ExternalAgentAdapter? adapter;
  final String? endpointUrl;
  final String? authHeader;
  final bool clearAuthHeader;
  final String? model;
  final bool includeModel;
  final bool? isDefault;
  final ExternalAgentThreadMode? threadMode;
  final String? avatarOverrideUrl;
  final bool includeAvatarOverrideUrl;
  final String? voiceOverrideId;
  final bool includeVoiceOverrideId;

  Map<String, dynamic> toJson() {
    final map = <String, dynamic>{};
    if (name != null) map['name'] = name!.trim();
    if (adapter != null) map['adapter'] = adapter!.wireValue;
    if (endpointUrl != null) map['endpoint_url'] = endpointUrl!.trim();
    if (clearAuthHeader) {
      map['clear_auth_header'] = true;
    } else if (_nonEmptyString(authHeader) != null) {
      map['auth_header'] = authHeader!.trim();
    }
    if (includeModel) map['model'] = _nonEmptyString(model);
    if (isDefault != null) map['is_default'] = isDefault;
    if (threadMode != null) map['thread_mode'] = threadMode!.wireValue;
    if (includeAvatarOverrideUrl) map['avatar_override_url'] = _nonEmptyString(avatarOverrideUrl);
    if (includeVoiceOverrideId) map['voice_override_id'] = _nonEmptyString(voiceOverrideId);
    return map;
  }
}

@immutable
class ExternalAgentVoiceTurnEvent {
  const ExternalAgentVoiceTurnEvent({
    required this.type,
    this.transcript,
    this.statusText,
    this.deltaText,
    this.replyText,
    this.audioUrl,
    this.audioBytes,
    this.audioContentType,
    this.chunkIndex,
    this.chunkText,
    this.isFinalChunk = false,
    this.streamedAudioChunks = 0,
    this.chatSessionId,
    this.delegated = false,
    this.jobId,
    this.routingMode,
    this.error,
  });

  final String type;
  final String? transcript;
  final String? statusText;
  final String? deltaText;
  final String? replyText;
  final String? audioUrl;
  final Uint8List? audioBytes;
  final String? audioContentType;
  final int? chunkIndex;
  final String? chunkText;
  final bool isFinalChunk;
  final int streamedAudioChunks;
  final String? chatSessionId;
  final bool delegated;
  final String? jobId;
  final String? routingMode;
  final String? error;
}

@immutable
class ExternalAgentRing {
  const ExternalAgentRing({
    required this.id,
    required this.agentId,
    required this.agentName,
    required this.reason,
    required this.title,
    required this.message,
    this.audioUrl,
    this.audioContentType,
    this.chatSessionId,
    this.messageId,
    this.replyText,
    this.sourceDevice,
    this.lockscreenCall = false,
  });

  final String id;
  final String agentId;
  final String agentName;
  final String reason;
  final String title;
  final String message;
  final String? audioUrl;
  final String? audioContentType;
  final String? chatSessionId;
  final String? messageId;
  final String? replyText;
  final String? sourceDevice;
  final bool lockscreenCall;

  bool get isCallbackReady => reason == 'callback_ready';

  factory ExternalAgentRing.fromJson(Map<String, dynamic> json) {
    return ExternalAgentRing(
      id: _nonEmptyString(json['id']) ?? '',
      agentId: _nonEmptyString(json['agent_id']) ?? '',
      agentName: _nonEmptyString(json['agent_name']) ?? 'Agent',
      reason: _nonEmptyString(json['reason']) ?? 'completed_work',
      title: _nonEmptyString(json['title']) ?? 'Agent update',
      message: _nonEmptyString(json['message']) ?? '',
      audioUrl: _nonEmptyString(json['audio_url']),
      audioContentType: _nonEmptyString(json['audio_content_type']),
      chatSessionId: _nonEmptyString(json['chat_session_id']),
      messageId: _nonEmptyString(json['message_id']),
      replyText: _nonEmptyString(json['reply_text']),
      sourceDevice: _nonEmptyString(json['source_device']),
      lockscreenCall: json['_lockscreen_call'] == true,
    );
  }
}

String? _nonEmptyString(Object? value) {
  if (value is! String) return null;
  final trimmed = value.trim();
  return trimmed.isEmpty ? null : trimmed;
}
