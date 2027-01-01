import 'dart:convert';

import 'package:http/http.dart' as http;

import 'package:omi/backend/http/shared.dart';
import 'package:omi/backend/schema/approval_request.dart';
import 'package:omi/env/env.dart';

class ApprovalApiException implements Exception {
  const ApprovalApiException(this.message, {this.statusCode});

  final String message;
  final int? statusCode;

  bool get isConflict => statusCode == 409;
  bool get isExpired => statusCode == 410;

  @override
  String toString() => message;
}

class ApprovalsApi {
  static String get _baseUrl => '${Env.apiBaseUrl}v1/approvals';

  static Future<List<ApprovalRequest>> listApprovals({
    ApprovalStatus? status,
    int limit = 50,
  }) async {
    final params = <String, String>{
      'limit': limit.clamp(1, 200).toString(),
      if (status != null) 'status': status.wireValue,
    };
    final uri = Uri.parse(_baseUrl).replace(queryParameters: params);
    final response = await makeApiCall(
      url: uri.toString(),
      headers: const {},
      body: '',
      method: 'GET',
      timeout: const Duration(seconds: 15),
    );
    if (response == null) {
      throw const ApprovalApiException('Could not reach server');
    }
    if (response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is List) {
        return decoded
            .whereType<Map<String, dynamic>>()
            .map(ApprovalRequest.fromJson)
            .where((item) => item.id.isNotEmpty)
            .toList();
      }
      return const [];
    }
    throw ApprovalApiException(
      _extractError(response, 'Failed to load approvals'),
      statusCode: response.statusCode,
    );
  }

  static Future<ApprovalRequest> decideApproval(
    String approvalId, {
    required ApprovalDecision decision,
    String? note,
  }) async {
    final encodedId = Uri.encodeComponent(approvalId);
    final trimmedNote = note?.trim();
    final payload = <String, dynamic>{
      'decision': decision.wireValue,
      'decided_via': 'phone',
      if (trimmedNote != null && trimmedNote.isNotEmpty) 'note': trimmedNote,
    };
    final response = await makeApiCall(
      url: '$_baseUrl/$encodedId/decision',
      headers: const {},
      body: jsonEncode(payload),
      method: 'POST',
      timeout: const Duration(seconds: 20),
      retries: 0,
    );
    if (response == null) {
      throw const ApprovalApiException('Could not reach server');
    }
    if (response.statusCode == 200) {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
      return ApprovalRequest.fromJson(decoded);
    }
    throw ApprovalApiException(
      _extractError(response, 'Failed to submit decision'),
      statusCode: response.statusCode,
    );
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
          if (first is Map && first['msg'] is String) {
            return (first['msg'] as String).trim();
          }
        }
      }
    } catch (_) {}
    return '$fallback (HTTP ${response.statusCode})';
  }
}
