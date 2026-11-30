import 'package:flutter/material.dart';

import '../../core/api_client.dart';

class RegisterScreen extends StatefulWidget {
  const RegisterScreen({super.key, required this.arabic, required this.api});

  final bool arabic;
  final ApiClient api;

  @override
  State<RegisterScreen> createState() => _RegisterScreenState();
}

class _RegisterScreenState extends State<RegisterScreen> {
  final name = TextEditingController();
  final email = TextEditingController();
  final password = TextEditingController();
  final otp = TextEditingController();
  String role = 'patient';
  String? otpRequestId;
  bool busy = false;
  String? message;

  @override
  void dispose() {
    name.dispose();
    email.dispose();
    password.dispose();
    otp.dispose();
    super.dispose();
  }

  Future<void> register() async {
    setState(() => busy = true);
    try {
      final result = await widget.api.register(
        name.text.trim(),
        email.text.trim(),
        password.text,
        role,
      );
      otpRequestId = (result['otp_request_id'] ?? '').toString();
      setState(
        () => message = widget.arabic
            ? 'تم إرسال رمز التحقق'
            : 'Verification OTP sent',
      );
    } catch (_) {
      setState(
        () => message = widget.arabic
            ? 'تعذر إنشاء الحساب'
            : 'Registration failed',
      );
    } finally {
      setState(() => busy = false);
    }
  }

  Future<void> verifyOtp() async {
    if (otpRequestId == null) return;
    setState(() => busy = true);
    try {
      await widget.api.verifyOtp(otpRequestId!, otp.text.trim());
      if (mounted) Navigator.of(context).pop();
    } catch (_) {
      setState(
        () => message = widget.arabic
            ? 'رمز التحقق غير صحيح'
            : 'Invalid verification code',
      );
    } finally {
      setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.arabic;
    return Scaffold(
      appBar: AppBar(title: Text(ar ? 'إنشاء حساب' : 'Create account')),
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          TextField(
            controller: name,
            decoration: InputDecoration(labelText: ar ? 'الاسم' : 'Name'),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: email,
            decoration: InputDecoration(
              labelText: ar ? 'البريد الإلكتروني' : 'Email',
            ),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: password,
            obscureText: true,
            decoration: InputDecoration(
              labelText: ar ? 'كلمة المرور' : 'Password',
            ),
          ),
          const SizedBox(height: 12),
          DropdownButtonFormField<String>(
            initialValue: role,
            decoration: InputDecoration(labelText: ar ? 'الدور' : 'Role'),
            items: [
              DropdownMenuItem(
                value: 'patient',
                child: Text(ar ? 'مريض' : 'Patient'),
              ),
              DropdownMenuItem(
                value: 'physician',
                child: Text(ar ? 'طبيب' : 'Physician'),
              ),
            ],
            onChanged: (value) => setState(() => role = value ?? 'patient'),
          ),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: busy ? null : register,
            child: Text(ar ? 'إرسال رمز التحقق' : 'Send OTP'),
          ),
          if (otpRequestId != null) ...[
            const SizedBox(height: 16),
            TextField(
              controller: otp,
              keyboardType: TextInputType.number,
              decoration: InputDecoration(
                labelText: ar ? 'رمز التحقق' : 'OTP code',
              ),
            ),
            FilledButton(
              onPressed: busy ? null : verifyOtp,
              child: Text(ar ? 'تأكيد الحساب' : 'Verify account'),
            ),
          ],
          if (message != null) Text(message!, textAlign: TextAlign.center),
        ],
      ),
    );
  }
}
