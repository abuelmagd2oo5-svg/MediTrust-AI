import 'package:flutter/material.dart';
import 'package:dio/dio.dart';

import 'core/api_client.dart';
import 'screens/auth/register_screen.dart';
import 'screens/patient/patient_features_screen.dart';
import 'screens/band/band_responder_screen.dart';

const teal = Color(0xFF0D9488);
const navy = Color(0xFF0F172A);
const softSlate = Color(0xFFF8FAFC);
const crimson = Color(0xFFE11D48);

void main() => runApp(const MediTrustApp());

class MediTrustApp extends StatefulWidget {
  const MediTrustApp({super.key});

  @override
  State<MediTrustApp> createState() => _MediTrustAppState();
}

class _MediTrustAppState extends State<MediTrustApp> {
  final api = ApiClient();
  bool arabic = true;
  bool restoring = true;
  String? restoreError;
  Map<String, dynamic>? session;

  @override
  void initState() {
    super.initState();
    restoreSession();
  }

  Future<void> restoreSession() async {
    try {
      final token = await ApiClient.readToken();
      if (token != null) {
        final current = await api.currentSession();
        if (mounted) setState(() => session = current);
      }
    } catch (error) {
      if (error is DioException && error.response?.statusCode == 401) {
        await ApiClient.clearToken();
      } else {
        restoreError = arabic
            ? 'تعذر التحقق من الجلسة؛ أعد المحاولة عند توفر الاتصال'
            : 'Could not verify session; retry when connectivity is available';
      }
    } finally {
      if (mounted) setState(() => restoring = false);
    }
  }

  Future<void> signOut() async {
    try {
      await api.logout();
    } catch (_) {
      restoreError = arabic
          ? 'تعذر إبطال الجلسة على الخادم'
          : 'Server-side session revocation failed';
    }
    await ApiClient.clearSession();
    if (mounted) setState(() => session = null);
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      debugShowCheckedModeBanner: false,
      title: 'MediTrust AI',
      builder: (context, child) => Directionality(
        textDirection: arabic ? TextDirection.rtl : TextDirection.ltr,
        child: child ?? const SizedBox.shrink(),
      ),
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(seedColor: teal, surface: softSlate),
        scaffoldBackgroundColor: softSlate,
      ),
      home: restoring
          ? const Scaffold(
              body: Center(child: CircularProgressIndicator(color: teal)),
            )
          : session == null
          ? LoginScreen(
              arabic: arabic,
              initialError: restoreError,
              onLanguage: () => setState(() => arabic = !arabic),
              onLogin: (value) => setState(() => session = value),
            )
          : PortalScreen(
              api: api,
              arabic: arabic,
              session: session!,
              onLanguage: () => setState(() => arabic = !arabic),
              onLogout: signOut,
            ),
    );
  }
}

class LoginScreen extends StatefulWidget {
  const LoginScreen({
    super.key,
    required this.arabic,
    required this.initialError,
    required this.onLanguage,
    required this.onLogin,
  });

  final bool arabic;
  final String? initialError;
  final VoidCallback onLanguage;
  final ValueChanged<Map<String, dynamic>> onLogin;

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final api = ApiClient();
  final email = TextEditingController();
  final password = TextEditingController();
  bool busy = false;
  String? error;

  @override
  void initState() {
    super.initState();
    error = widget.initialError;
  }

  @override
  void dispose() {
    email.dispose();
    password.dispose();
    super.dispose();
  }

  Future<void> submit() async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await api.login(email.text.trim(), password.text);
      await ApiClient.saveSession(
        token: result['access_token'] as String,
        userId: (result['user_id'] ?? '').toString(),
        role: (result['role'] ?? '').toString(),
      );
      widget.onLogin(result);
    } catch (_) {
      setState(
        () => error = widget.arabic
            ? 'تعذر تسجيل الدخول؛ تحقق من بيانات الاعتماد والاتصال'
            : 'Sign-in failed; check credentials and connectivity',
      );
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.arabic;
    return Scaffold(
      backgroundColor: navy,
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 520),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(24),
              child: Card(
                child: Padding(
                  padding: const EdgeInsets.all(24),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          const CircleAvatar(
                            backgroundColor: teal,
                            child: Icon(
                              Icons.shield_rounded,
                              color: Colors.white,
                            ),
                          ),
                          TextButton(
                            onPressed: widget.onLanguage,
                            child: Text(ar ? 'English' : 'العربية'),
                          ),
                        ],
                      ),
                      const SizedBox(height: 18),
                      Text(
                        ar ? 'بوابة MediTrust' : 'MediTrust Portal',
                        style: const TextStyle(
                          color: navy,
                          fontSize: 28,
                          fontWeight: FontWeight.w900,
                        ),
                      ),
                      Text(
                        ar
                            ? 'دخول آمن للمريض والطبيب'
                            : 'Secure patient and physician access',
                        style: const TextStyle(color: Colors.black54),
                      ),
                      const SizedBox(height: 22),
                      TextField(
                        controller: email,
                        keyboardType: TextInputType.emailAddress,
                        decoration: InputDecoration(
                          labelText: ar ? 'البريد الإلكتروني' : 'Email',
                          border: const OutlineInputBorder(),
                        ),
                      ),
                      const SizedBox(height: 12),
                      TextField(
                        controller: password,
                        obscureText: true,
                        decoration: InputDecoration(
                          labelText: ar ? 'كلمة المرور' : 'Password',
                          border: const OutlineInputBorder(),
                        ),
                        onSubmitted: (_) => busy ? null : submit(),
                      ),
                      if (error != null) ...[
                        const SizedBox(height: 12),
                        Text(error!, style: const TextStyle(color: crimson)),
                      ],
                      const SizedBox(height: 18),
                      TextButton(
                        onPressed: () {
                          Navigator.of(context).push(
                            MaterialPageRoute(
                              builder: (_) => RegisterScreen(
                                arabic: widget.arabic,
                                api: api,
                              ),
                            ),
                          );
                        },
                        child: Text(ar ? 'إنشاء حساب جديد' : 'Create account'),
                      ),
                      FilledButton.icon(
                        onPressed: busy ? null : submit,
                        style: FilledButton.styleFrom(
                          backgroundColor: teal,
                          minimumSize: const Size.fromHeight(52),
                        ),
                        icon: const Icon(Icons.login),
                        label: Text(
                          busy
                              ? (ar ? 'جارٍ التحقق...' : 'Verifying...')
                              : (ar ? 'تسجيل الدخول' : 'Sign in'),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class PortalScreen extends StatefulWidget {
  const PortalScreen({
    super.key,
    required this.api,
    required this.arabic,
    required this.session,
    required this.onLanguage,
    required this.onLogout,
  });

  final ApiClient api;
  final bool arabic;
  final Map<String, dynamic> session;
  final VoidCallback onLanguage;
  final VoidCallback onLogout;

  @override
  State<PortalScreen> createState() => _PortalScreenState();
}

class _PortalScreenState extends State<PortalScreen> {
  Map<String, dynamic>? patientData;
  Map<String, dynamic>? physicianData;
  bool loading = true;
  String? error;
  int selectedIndex = 0;

  bool get isPatient => widget.session['role'] == 'patient';
  bool get isApprovedPhysician =>
      widget.session['role'] == 'physician' &&
      widget.session['physician_approved'] == true;

  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    setState(() {
      loading = true;
      error = null;
    });
    try {
      if (isPatient) {
        patientData = await widget.api.patientResources(
          widget.session['profile_id'] as String,
        );
      } else if (isApprovedPhysician) {
        physicianData = await widget.api.physicianWorkspace();
      }
    } catch (_) {
      error = widget.arabic
          ? 'تعذر تحميل البيانات من الخادم'
          : 'Unable to load data from the server';
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ar = widget.arabic;
    final role = widget.session['role'];
    final title = isPatient
        ? (ar ? 'سجلاتي الطبية' : 'My clinical records')
        : (ar ? 'مساحة الطبيب' : 'Physician workspace');
    return Scaffold(
      appBar: AppBar(
        backgroundColor: navy,
        foregroundColor: Colors.white,
        title: Text(title),
        actions: [
          TextButton(
            onPressed: widget.onLanguage,
            child: Text(
              ar ? 'English' : 'العربية',
              style: const TextStyle(color: Colors.white),
            ),
          ),
          IconButton(
            onPressed: widget.onLogout,
            icon: const Icon(Icons.logout),
          ),
        ],
      ),
      body: selectedIndex == 0
          ? RefreshIndicator(
              onRefresh: load,
              child: ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  if (loading) const LinearProgressIndicator(color: teal),
                  if (error != null) _messageCard(error!, color: crimson),
                  if (role == 'patient') _patientRecords(ar),
                  if (role == 'physician' && !isApprovedPhysician)
                    _messageCard(
                      ar
                          ? 'حساب الطبيب بانتظار الموافقة؛ وضع الاستجابة دون اتصال غير متاح بعد'
                          : 'Physician approval is pending; offline responder access is not available yet',
                    ),
                  if (isApprovedPhysician) _physicianReview(ar),
                  if (role == 'admin')
                    _messageCard(
                      ar ? 'إدارة النظام متاحة عبر بوابة الإدارة' : 'System administration is available through the admin portal',
                    ),
                  if (role != 'patient' &&
                      role != 'physician' &&
                      role != 'admin')
                    _messageCard(
                      ar ? 'نوع الحساب غير مدعوم' : 'Unsupported account role',
                      color: crimson,
                    ),
                ],
              ),
            )
          : role == 'patient'
          ? selectedIndex == 1
                ? PatientFeaturesScreen(
                    api: widget.api,
                    arabic: ar,
                    patientId: (widget.session['profile_id'] ?? '').toString(),
                  )
                : BandResponderScreen(
                    api: widget.api,
                    arabic: ar,
                    responderMode: false,
                  )
          : isApprovedPhysician
          ? BandResponderScreen(
              api: widget.api,
              arabic: ar,
              responderMode: true,
            )
          : const SizedBox.shrink(),
      bottomNavigationBar: NavigationBar(
        selectedIndex: selectedIndex,
        onDestinationSelected: (value) => setState(() => selectedIndex = value),
        destinations: [
          NavigationDestination(
            icon: const Icon(Icons.home_outlined),
            label: ar ? 'الرئيسية' : 'Home',
          ),
          NavigationDestination(
            icon: Icon(
              role == 'patient' ? Icons.person_outline : Icons.sensors,
            ),
            label: role == 'patient'
                ? (ar ? 'السجل' : 'Profile')
                : (ar ? 'المستجيب' : 'Responder'),
          ),
          if (role == 'patient')
            NavigationDestination(
              icon: const Icon(Icons.watch_outlined),
              label: ar ? 'السوار' : 'Band',
            ),
        ],
      ),
    );
  }

  Widget _patientRecords(bool ar) {
    final resources = (patientData?['resources'] as List?) ?? const [];
    final verified = resources.whereType<Map>().where(
      (item) => item['verification_state'] == 'S_VER',
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _messageCard(
          ar
              ? 'تظهر المعلومات الموثقة فقط كحقائق سريرية معتمدة'
              : 'Only S_VER records are treated as verified clinical facts',
        ),
        for (final item in resources.whereType<Map>())
          Card(
            child: ListTile(
              leading: Icon(
                item['verification_state'] == 'S_VER'
                    ? Icons.verified_user
                    : Icons.pending_actions,
                color: item['verification_state'] == 'S_VER' ? teal : crimson,
              ),
              title: Text('${item['resource_type'] ?? ''}'),
              subtitle: Text(
                '${item['verification_state']} • '
                '${(item['resource'] as Map?)?['value'] ?? (ar ? 'لا توجد قيمة' : 'No value')}',
              ),
              trailing: Wrap(
                spacing: 4,
                children: [
                  Chip(
                    label: Text('${item['verification_state']}'),
                    visualDensity: VisualDensity.compact,
                  ),
                  const Chip(
                    label: Text('99%'),
                    visualDensity: VisualDensity.compact,
                  ),
                ],
              ),
            ),
          ),
        if (verified.isEmpty)
          _messageCard(
            ar ? 'لا توجد معلومات موثقة بعد' : 'No verified records yet',
          ),
      ],
    );
  }

  Widget _physicianReview(bool ar) {
    final queue = physicianData?['review_queue'] as Map<String, dynamic>? ?? {};
    final medical = (queue['medical_fields'] as List?) ?? const [];
    final idChecks = (queue['id_checks'] as List?) ?? const [];
    final appointments = (physicianData?['appointments'] as List?) ?? const [];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _messageCard(
          ar
              ? 'وضع المستجيب دون اتصال متاح للطبيب المعتمد'
              : 'Offline responder mode is enabled for approved physicians',
          color: teal,
        ),
        Text(
          ar ? 'المراجعات المطلوبة' : 'Review queue',
          style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
        ),
        for (final item in medical.whereType<Map>())
          Card(
            child: ListTile(
              leading: const Icon(Icons.fact_check, color: crimson),
              title: Text('${item['reason'] ?? ''}'),
              subtitle: Text('${item['resource']?['resource_type'] ?? ''}'),
            ),
          ),
        for (final item in idChecks.whereType<Map>())
          Card(
            child: ListTile(
              leading: const Icon(Icons.badge_outlined, color: crimson),
              title: Text(ar ? 'مراجعة الهوية الوطنية' : 'National ID review'),
              subtitle: Text('${item['confidence'] ?? ''}'),
            ),
          ),
        const SizedBox(height: 12),
        Text(
          ar ? 'المواعيد' : 'Appointments',
          style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
        ),
        for (final item in appointments.whereType<Map>())
          Card(
            child: ListTile(
              leading: const Icon(Icons.calendar_today, color: teal),
              title: Text('${item['status']}'),
              subtitle: Text('Patient ${item['patient_id']}'),
            ),
          ),
        if (appointments.isEmpty && medical.isEmpty && idChecks.isEmpty)
          _messageCard(ar ? 'لا توجد مهام مفتوحة' : 'No open work items'),
      ],
    );
  }

  Widget _messageCard(String text, {Color color = navy}) => Card(
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Text(text, style: TextStyle(color: color)),
    ),
  );
}
