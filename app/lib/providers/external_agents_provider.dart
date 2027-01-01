import 'dart:async';

import 'package:collection/collection.dart';
import 'package:flutter/widgets.dart';
import 'package:provider/provider.dart';

import 'package:omi/backend/http/api/external_agents.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/env/env.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/utils/logger.dart';

typedef ExternalAgentsListLoader = Future<List<ExternalAgent>> Function({bool refresh});
typedef ExternalAgentCreator = Future<ExternalAgent> Function(ExternalAgentCreatePayload payload);
typedef ExternalAgentUpdater = Future<ExternalAgent> Function(String agentId, ExternalAgentUpdatePayload payload);
typedef ExternalAgentDeleter = Future<void> Function(String agentId);
typedef ExternalAgentTester = Future<ExternalAgentTestResult> Function(String agentId);

class ExternalAgentsProvider with ChangeNotifier {
  ExternalAgentsProvider({
    ExternalAgentsListLoader? listAgents,
    ExternalAgentCreator? createAgent,
    ExternalAgentUpdater? updateAgent,
    ExternalAgentDeleter? deleteAgent,
    ExternalAgentTester? testAgent,
    bool Function()? isSignedIn,
    List<ExternalAgent>? initialAgents,
    String? initialSelectedAgentId,
  })  : _listAgents = listAgents ?? ExternalAgentsApi.listAgents,
        _createAgent = createAgent ?? ExternalAgentsApi.createAgent,
        _updateAgent = updateAgent ?? ExternalAgentsApi.updateAgent,
        _deleteAgent = deleteAgent ?? ExternalAgentsApi.deleteAgent,
        _testAgent = testAgent ?? ExternalAgentsApi.testAgent,
        _isSignedIn = isSignedIn ?? (() => AuthService.instance.isSignedIn()),
        _agents = List<ExternalAgent>.from(initialAgents ?? const []),
        _selectedAgentId = initialSelectedAgentId,
        _hasLoaded = initialAgents != null;

  final ExternalAgentsListLoader _listAgents;
  final ExternalAgentCreator _createAgent;
  final ExternalAgentUpdater _updateAgent;
  final ExternalAgentDeleter _deleteAgent;
  final ExternalAgentTester _testAgent;
  final bool Function() _isSignedIn;

  List<ExternalAgent> _agents;
  List<ExternalAgent> get agents => List.unmodifiable(_agents);

  bool _isLoading = false;
  bool get isLoading => _isLoading;

  bool _hasLoaded;
  bool get hasLoaded => _hasLoaded;

  String? _error;
  String? get error => _error;

  String? _selectedAgentId;
  String? get selectedAgentId => _selectedAgentId;

  final Map<String, ExternalAgentTestResult> _testResults = {};
  final Set<String> _testingAgentIds = {};

  int _sessionGeneration = 0;

  ExternalAgent? get defaultAgent => _agents.firstWhereOrNull((a) => a.isDefault);

  ExternalAgent? get activeAgent {
    if (_selectedAgentId == kBuiltinExternalAgentSelector) return null;
    if (_selectedAgentId != null) {
      final matched = _agents.firstWhereOrNull((a) => a.id == _selectedAgentId);
      if (matched != null) return matched;
    }
    return defaultAgent;
  }

  bool get isBuiltinSelected => activeAgent == null;

  String? get effectiveExternalAgentIdForTurn {
    final active = activeAgent;
    if (active != null) return active.id;
    if (_selectedAgentId == kBuiltinExternalAgentSelector || defaultAgent != null) {
      return kBuiltinExternalAgentSelector;
    }
    return null;
  }

  String? get effectiveThreadModeForTurn => activeAgent?.threadMode.wireValue;

  ExternalAgentTestResult? testResultFor(String agentId) => _testResults[agentId];

  bool isTesting(String agentId) => _testingAgentIds.contains(agentId);

  Future<void> ensureLoaded() async {
    if (_hasLoaded || _isLoading) return;
    if (!Env.selfhosted && identical(_listAgents, ExternalAgentsApi.listAgents)) return;
    if (!_isSignedIn()) return;
    await fetchAgents();
  }

  void scheduleEnsureLoaded() {
    if (_hasLoaded || _isLoading) return;
    if (!Env.selfhosted && identical(_listAgents, ExternalAgentsApi.listAgents)) return;
    if (!_isSignedIn()) return;
    scheduleMicrotask(() {
      if (!_hasLoaded && !_isLoading) {
        unawaited(fetchAgents());
      }
    });
  }

  Future<void> fetchAgents({bool refresh = false}) async {
    final generation = _sessionGeneration;
    _isLoading = true;
    _error = null;
    notifyListeners();

    try {
      final fetched = await _listAgents(refresh: refresh);
      if (generation != _sessionGeneration) return;
      _agents = fetched;
      _hasLoaded = true;
      if (_selectedAgentId != null &&
          _selectedAgentId != kBuiltinExternalAgentSelector &&
          _agents.every((a) => a.id != _selectedAgentId)) {
        _selectedAgentId = null;
      }
    } catch (e) {
      if (generation != _sessionGeneration) return;
      Logger.warning('External agents failed to load: $e');
      _error = e.toString();
    } finally {
      if (generation == _sessionGeneration) {
        _isLoading = false;
        notifyListeners();
      }
    }
  }

  void selectAgent(String? agentId) {
    final normalized = (agentId == null || agentId.trim().isEmpty || agentId == kBuiltinExternalAgentSelector)
        ? kBuiltinExternalAgentSelector
        : agentId.trim();
    if (_selectedAgentId == normalized) return;
    _selectedAgentId = normalized;
    notifyListeners();
  }

  void followDefaultAgent() {
    if (_selectedAgentId == null) return;
    _selectedAgentId = null;
    notifyListeners();
  }

  Future<ExternalAgent> createAgent(ExternalAgentCreatePayload payload) async {
    final generation = _sessionGeneration;
    _error = null;
    final created = await _createAgent(payload);
    if (generation != _sessionGeneration) return created;
    _upsertAgent(created);
    _hasLoaded = true;
    notifyListeners();
    return created;
  }

  Future<ExternalAgent> updateAgent(String agentId, ExternalAgentUpdatePayload payload) async {
    final generation = _sessionGeneration;
    _error = null;
    final updated = await _updateAgent(agentId, payload);
    if (generation != _sessionGeneration) return updated;
    _upsertAgent(updated);
    notifyListeners();
    return updated;
  }

  Future<void> setDefaultAgent(String? agentId) async {
    if (agentId == null || agentId == kBuiltinExternalAgentSelector) {
      final current = defaultAgent;
      if (current == null) return;
      await updateAgent(current.id, const ExternalAgentUpdatePayload(isDefault: false));
      return;
    }
    await updateAgent(agentId, const ExternalAgentUpdatePayload(isDefault: true));
  }

  Future<void> deleteAgent(String agentId) async {
    final generation = _sessionGeneration;
    _error = null;
    await _deleteAgent(agentId);
    if (generation != _sessionGeneration) return;
    _agents = _agents.where((a) => a.id != agentId).toList();
    _testResults.remove(agentId);
    if (_selectedAgentId == agentId) {
      _selectedAgentId = null;
    }
    notifyListeners();
  }

  Future<ExternalAgentTestResult> testAgent(String agentId) async {
    final generation = _sessionGeneration;
    _testingAgentIds.add(agentId);
    notifyListeners();
    try {
      final result = await _testAgent(agentId);
      if (generation != _sessionGeneration) return result;
      _testResults[agentId] = result;
      final index = _agents.indexWhere((a) => a.id == agentId);
      if (index != -1) {
        final existing = _agents[index];
        final effectiveVoice = existing.voiceOverrideId ?? result.discovered.voiceId;
        final effectiveAvatar = existing.avatarOverrideUrl ?? result.discovered.avatarUrl;
        _agents[index] = existing.copyWith(
          discovered: result.discovered,
          effectiveVoiceId: effectiveVoice,
          effectiveAvatarUrl: effectiveAvatar,
        );
      }
      return result;
    } finally {
      if (generation == _sessionGeneration) {
        _testingAgentIds.remove(agentId);
        notifyListeners();
      }
    }
  }

  void _upsertAgent(ExternalAgent agent) {
    final updatedList = <ExternalAgent>[];
    var replaced = false;
    for (final existing in _agents) {
      if (existing.id == agent.id) {
        updatedList.add(agent);
        replaced = true;
      } else if (agent.isDefault && existing.isDefault) {
        updatedList.add(existing.copyWith(isDefault: false));
      } else {
        updatedList.add(existing);
      }
    }
    if (!replaced) {
      updatedList.add(agent);
    }
    _agents = updatedList;
  }

  void clearUserData() {
    _sessionGeneration++;
    _agents = [];
    _selectedAgentId = null;
    _testResults.clear();
    _testingAgentIds.clear();
    _isLoading = false;
    _hasLoaded = false;
    _error = null;
    notifyListeners();
  }
}

ExternalAgentsProvider? maybeWatchExternalAgents(BuildContext context) {
  try {
    return context.watch<ExternalAgentsProvider>();
  } on ProviderNotFoundException {
    return null;
  }
}

ExternalAgentsProvider? maybeReadExternalAgents(BuildContext context) {
  try {
    return context.read<ExternalAgentsProvider>();
  } on ProviderNotFoundException {
    return null;
  }
}
