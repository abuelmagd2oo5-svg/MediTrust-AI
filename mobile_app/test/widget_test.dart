import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:meditrust_mobile/core/api_client.dart';
import 'package:meditrust_mobile/main.dart';

void main() {
  test('API base URL uses the platform default', () {
    final expectedBaseUrl =
        kIsWeb ? 'http://127.0.0.1:8000' : 'http://10.0.2.2:8000';

    expect(ApiClient().dio.options.baseUrl, expectedBaseUrl);
  });

  testWidgets('MediTrust login screen renders', (WidgetTester tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: LoginScreen(
          arabic: true,
          initialError: null,
          onLanguage: () {},
          onLogin: (_) {},
        ),
      ),
    );
    expect(find.text('بوابة MediTrust'), findsOneWidget);
    expect(find.text('تسجيل الدخول'), findsOneWidget);
    expect(find.byType(TextField), findsNWidgets(2));
  });
}
