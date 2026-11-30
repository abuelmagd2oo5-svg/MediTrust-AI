import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

class ApiClient {
  ApiClient({String? baseUrl})
    : dio = Dio(
        BaseOptions(
          baseUrl:
              baseUrl ??
              const String.fromEnvironment(
                'API_BASE_URL',
                defaultValue:
                    kIsWeb
                        ? 'http://127.0.0.1:8000'
                        : 'http://10.0.2.2:8000',
              ),
          connectTimeout: const Duration(seconds: 8),
          receiveTimeout: const Duration(seconds: 8),
        ),
      ) {
    dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) async {
          final token = await readToken();
          if (token != null && token.isNotEmpty) {
            options.headers['Authorization'] = 'Bearer $token';
          }
          handler.next(options);
        },
      ),
    );
  }

  final Dio dio;
  static const _secure = FlutterSecureStorage();
  static const tokenKey = 'meditrust.jwt';

  static Future<void> saveToken(String token) =>
      _secure.write(key: tokenKey, value: token);

  static Future<String?> readToken() => _secure.read(key: tokenKey);

  static Future<void> clearToken() => _secure.delete(key: tokenKey);

  static Future<void> saveSession({
    required String token,
    required String userId,
    required String role,
  }) async {
    await saveToken(token);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('meditrust.user_id', userId);
    await prefs.setString('meditrust.role', role);
  }

  static Future<void> clearSession() async {
    await clearToken();
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove('meditrust.user_id');
    await prefs.remove('meditrust.role');
  }

  Future<Map<String, dynamic>> login(String email, String password) async {
    final response = await dio.post(
      '/api/auth/login',
      data: {'email': email, 'password': password},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> register(
    String name,
    String email,
    String password,
    String role,
  ) async {
    final response = await dio.post(
      '/api/auth/register',
      data: {'name': name, 'email': email, 'password': password, 'role': role},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> verifyOtp(
    String otpRequestId,
    String code,
  ) async {
    final response = await dio.post(
      '/api/auth/verify-otp',
      data: {'otp_request_id': otpRequestId, 'code': code},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> idCheck(
    String patientId,
    String nationalId,
  ) async {
    final response = await dio.post(
      '/api/identity/id-check',
      data: {
        'patient_id': patientId,
        'national_id': nationalId,
        'confidence': 0.99,
      },
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> currentSession() async {
    final response = await dio.get('/api/auth/me');
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<void> logout() async {
    await dio.post('/api/auth/logout');
  }

  Future<Map<String, dynamic>> patientResources(String patientId) async {
    final response = await dio.get(
      '/api/clinical/patients/$patientId/resources',
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> physicianWorkspace() async {
    final results = await Future.wait([
      dio.get('/api/clinical/review-queue'),
      dio.get('/api/scheduling/appointments'),
    ]);
    return {
      'review_queue': Map<String, dynamic>.from(results[0].data as Map),
      'appointments': List<dynamic>.from(results[1].data as List),
    };
  }

  Future<Map<String, dynamic>> reviewResource(
    String resourceId, {
    String resolution = 'accept_incoming',
  }) async {
    final response = await dio.post(
      '/api/clinical/resources/$resourceId/review',
      data: {'resolution': resolution},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> reviewIdCheck(String idCheckId) async {
    final response = await dio.post(
      '/api/clinical/id-checks/$idCheckId/review',
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> updateAppointment(
    String appointmentId,
    String status,
  ) async {
    final response = await dio.patch(
      '/api/scheduling/appointments/$appointmentId/status',
      data: {'status': status},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> correctionRequest(
    String resourceId,
    String reason,
  ) async {
    final response = await dio.post(
      '/api/correction-requests',
      data: {'resource_id': resourceId, 'reason': reason},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> fhirExport(String patientId) async {
    final response = await dio.get('/api/fhir/Patient/$patientId/\$export');
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<List<dynamic>> physicians({String? specialty}) async {
    final response = await dio.get(
      '/api/physicians/search',
      queryParameters: specialty == null ? null : {'specialty': specialty},
    );
    return List<dynamic>.from(response.data as List);
  }

  Future<List<dynamic>> consents() async {
    final response = await dio.get('/api/consents');
    return List<dynamic>.from(response.data as List);
  }

  Future<Map<String, dynamic>> assistant(String message) async {
    final response = await dio.post(
      '/api/assistant/message',
      data: {'message': message},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> pairBand(String tagUid) async {
    final response = await dio.post(
      '/api/band/pair',
      data: {'tag_uid': tagUid},
    );
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> lostBand(String bandId) async {
    final response = await dio.post('/api/band/$bandId/lost');
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<Map<String, dynamic>> responderKeys() async {
    final response = await dio.get('/api/band/responder-keys');
    return Map<String, dynamic>.from(response.data as Map);
  }

  Future<List<dynamic>> emergencyContacts() async {
    final response = await dio.get('/api/emergency-contacts');
    return List<dynamic>.from(response.data as List);
  }

  Future<List<dynamic>> dependents() async {
    final response = await dio.get('/api/dependents');
    return List<dynamic>.from(response.data as List);
  }
}
