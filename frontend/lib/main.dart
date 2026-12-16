import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'models/models.dart';
import 'pages/home_router.dart';
import 'pages/login_page.dart';
import 'pages/splash_page.dart';
import 'services/app_prefs.dart';
import 'services/app_session.dart';
import 'theme/app_theme.dart';
import 'widgets/common_widgets.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await appPrefs.load();
  session = AppSession.live();
  runApp(const MediCueApp());
}

/// The app's languages.
const supportedLocales = [Locale('en'), Locale('ar')];

/// Puts the app's text size on top of the phone's own setting.
Widget withAppTextScale(BuildContext context, Widget? child) {
  final media = MediaQuery.of(context);
  final scale = appPrefs.textScale;
  return MediaQuery(
    data:
        scale == 1.0
            ? media
            : media.copyWith(
              textScaler: TextScaler.linear(
                (media.textScaler.scale(14) / 14 * scale).clamp(1.0, 2.0),
              ),
            ),
    child: child ?? const SizedBox.shrink(),
  );
}

class MediCueApp extends StatefulWidget {
  const MediCueApp({super.key});

  @override
  State<MediCueApp> createState() => _MediCueAppState();
}

class _MediCueAppState extends State<MediCueApp> with WidgetsBindingObserver {
  String _language = appPrefs.language;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    appPrefs.addListener(_prefsChanged);
    // Log out, or a refresh token that expired: back to the login screen.
    session.onLoggedOut = () {
      session.navigatorKey.currentState?.pushAndRemoveUntil(
        MaterialPageRoute(builder: (_) => const LoginPage()),
        (_) => false,
      );
    };
  }

  @override
  void dispose() {
    appPrefs.removeListener(_prefsChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  /// Back in front: the reminders cover the next 7 days, so plan them again.
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) session.syncReminders();
  }

  void _prefsChanged() {
    final languageChanged = _language != appPrefs.language;
    _language = appPrefs.language;
    setState(() {});
    if (languageChanged) {
      // Texts come from tr(), which no widget listens to: rebuild everything,
      // and schedule the reminders again in the new language.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        void rebuild(Element element) {
          element.markNeedsBuild();
          element.visitChildren(rebuild);
        }

        final root = session.navigatorKey.currentContext;
        if (root is Element) {
          root.markNeedsBuild();
          root.visitChildren(rebuild);
        }
      });
      session.syncReminders();
    }
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      navigatorKey: session.navigatorKey,
      debugShowCheckedModeBanner: false,
      title: 'MediCue',
      theme: buildAppTheme(),
      locale: appPrefs.locale,
      supportedLocales: supportedLocales,
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      builder: withAppTextScale,
      home: const StartupGate(),
    );
  }
}

/// Signs back in with the saved refresh token, or shows the splash screen.
class StartupGate extends StatefulWidget {
  const StartupGate({super.key});

  @override
  State<StartupGate> createState() => _StartupGateState();
}

class _StartupGateState extends State<StartupGate> {
  late final Future<AppUser?> _restoring = session.restore();

  @override
  Widget build(BuildContext context) {
    return FutureBuilder<AppUser?>(
      future: _restoring,
      builder: (context, snapshot) {
        if (snapshot.connectionState != ConnectionState.done) {
          return const Scaffold(
            backgroundColor: AppColors.background,
            body: Center(child: CircularProgressIndicator(color: AppColors.primary)),
          );
        }
        final user = snapshot.data;
        return user == null ? const SplashPage() : homeFor(user);
      },
    );
  }
}
