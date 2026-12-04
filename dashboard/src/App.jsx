import React, { useState, useEffect, useRef, useCallback } from 'react';
import { 
  Activity, 
  MapPin, 
  Radio, 
  Navigation, 
  Bell, 
  Terminal, 
  BarChart3, 
  Settings, 
  LogOut, 
  ShieldAlert,
  Wifi, 
  WifiOff, 
  User, 
  Clock, 
  RefreshCw, 
  Building2,
  AlertTriangle,
  ChevronRight,
  ShieldCheck,
  Cpu,
  Layers,
  Lock,
  Mail,
  Menu,
  X as CloseIcon,
  Sparkles
} from 'lucide-react';

import { authService, opsService, getBaseUrl, getWsUrl, aiService, formatAuthError, isOnline, subscribeNetworkStatus } from './services/api';
import Overview from './components/Overview';
import ActiveRequests from './components/ActiveRequests';
import JunctionMonitoring from './components/JunctionMonitoring';
import RoutePlanner from './components/RoutePlanner';
import NearbyVehicleAlerts from './components/NearbyVehicleAlerts';
import DiagnosticsTesting from './components/DiagnosticsTesting';
import AnalyticsReports from './components/AnalyticsReports';
import ReliabilityMonitor from './components/ReliabilityMonitor';
import SystemSettings from './components/SystemSettings';
import HospitalFleetRegistry from './components/HospitalFleetRegistry';

const NAV_GROUPS = [
  {
    title: 'CORRIDOR SURVEILLANCE',
    items: [
      { id: 'overview', label: 'Operations Overview', icon: Activity },
      { id: 'requests', label: 'Priority Requests', icon: Radio, badgeKey: 'active_requests' },
      { id: 'junctions', label: 'Junction Fleet Grid', icon: MapPin },
      { id: 'routes', label: 'Dijkstra Corridor Planner', icon: Navigation }
    ]
  },
  {
    title: 'MUNICIPAL ASSETS',
    items: [
      { id: 'hospitals', label: 'Hospitals & Fleet Hub', icon: Building2 },
      { id: 'alerts', label: 'Advisory Test Alerts', icon: Bell }
    ]
  },
  {
    title: 'ENGINEERING & AUDIT',
    items: [
      { id: 'diagnostics', label: 'Virtual Hardware Lab', icon: Terminal, accent: 'amber' },
      { id: 'reliability', label: 'RF Telemetry Monitor', icon: Wifi },
      { id: 'analytics', label: 'Audit Ledger & Reports', icon: BarChart3 }
    ]
  },
  {
    title: 'SYSTEM CONTROL',
    items: [
      { id: 'settings', label: 'Platform Settings', icon: Settings }
    ]
  }
];

const VALID_TAB_IDS = new Set(NAV_GROUPS.flatMap(g => g.items.map(i => i.id)));

function resolveInitialTab() {
  if (typeof window !== 'undefined') {
    const seg = window.location.pathname.replace(/^\/+|\/+$/g, '').split('/')[0];
    if (seg && VALID_TAB_IDS.has(seg)) {
      return seg;
    }
    const saved = localStorage.getItem('ROUTEX_ACTIVE_TAB');
    if (saved && VALID_TAB_IDS.has(saved)) {
      return saved;
    }
  }
  return 'overview';
}

export default function App() {
  const [user, setUser] = useState(() => {
    try {
      const token = localStorage.getItem('ROUTEX_TOKEN');
      const saved = localStorage.getItem('ROUTEX_USER');
      if (!token || !saved || saved === 'undefined') return null;
      return JSON.parse(saved);
    } catch {
      localStorage.removeItem('ROUTEX_USER');
      localStorage.removeItem('ROUTEX_TOKEN');
      return null;
    }
  });
  const [activeTab, setActiveTab] = useState(() => resolveInitialTab());
  const isFetchingRef = useRef(false);

  const navigateToTab = useCallback((tabId) => {
    const nextTab = VALID_TAB_IDS.has(tabId) ? tabId : 'overview';
    setActiveTab(nextTab);
    try {
      localStorage.setItem('ROUTEX_ACTIVE_TAB', nextTab);
      if (typeof window !== 'undefined' && window.location.protocol.startsWith('http')) {
        const targetPath = nextTab === 'overview' ? '/' : `/${nextTab}`;
        if (window.location.pathname !== targetPath) {
          window.history.pushState({ tab: nextTab }, '', targetPath);
        }
      }
    } catch {}
  }, []);

  useEffect(() => {
    const onPopState = () => {
      const seg = window.location.pathname.replace(/^\/+|\/+$/g, '').split('/')[0];
      const next = seg && VALID_TAB_IDS.has(seg) ? seg : 'overview';
      setActiveTab(next);
      try { localStorage.setItem('ROUTEX_ACTIVE_TAB', next); } catch {}
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);
  
  // Application Data States
  const [analytics, setAnalytics] = useState(null);
  const [junctions, setJunctions] = useState([]);
  const [activeRequests, setActiveRequests] = useState([]);
  const [alerts, setAlerts] = useState([]);
  const [devices, setDevices] = useState([]);
  const [networkOnline, setNetworkOnline] = useState(() => isOnline());
  const [wsState, setWsState] = useState('DISCONNECTED'); // 'CONNECTING' | 'LIVE' | 'RECONNECTING' | 'DISCONNECTED'
  const [lastTelemetryTime, setLastTelemetryTime] = useState(null);
  const [aiStatus, setAiStatus] = useState(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [fetchError, setFetchError] = useState(null);

  // Login Form States
  const [loginEmail, setLoginEmail] = useState(() => (import.meta.env.PROD ? '' : 'operator@routex.org'));
  const [loginPassword, setLoginPassword] = useState('');
  const [loginError, setLoginError] = useState('');
  const [loginLoading, setLoginLoading] = useState(false);
  const [serverModalOpen, setServerModalOpen] = useState(false);
  const [serverUrlInput, setServerUrlInput] = useState(() => localStorage.getItem('ROUTEX_API_URL') || getBaseUrl());
  const [serverSavedNotice, setServerSavedNotice] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [testingEndpoint, setTestingEndpoint] = useState(false);
  const [endpointHealth, setEndpointHealth] = useState({
    status: 'CONNECTING', // 'CONNECTING' | 'CONNECTED' | 'UNAVAILABLE' | 'TIMEOUT'
    latencyMs: null,
    database: null
  });

  const probeEndpointHealth = async (url) => {
    setEndpointHealth(prev => ({ ...prev, status: 'CONNECTING' }));
    const target = url || getBaseUrl();
    const res = await authService.testEndpoint(target);
    if (res.ok) {
      setEndpointHealth({
        status: 'CONNECTED',
        latencyMs: res.latencyMs,
        database: res.data?.database || 'CONNECTED'
      });
      setTestResult(res);
    } else {
      const isTimeout = res.error && (res.error.toLowerCase().includes('timeout') || res.status === 504);
      setEndpointHealth({
        status: isTimeout ? 'TIMEOUT' : 'UNAVAILABLE',
        latencyMs: res.latencyMs,
        database: 'DISCONNECTED',
        error: res.error
      });
      setTestResult(res);
    }
  };

  useEffect(() => {
    probeEndpointHealth();
  }, []);

  const handleTestEndpoint = async () => {
    setTestingEndpoint(true);
    await probeEndpointHealth(serverUrlInput || getBaseUrl());
    setTestingEndpoint(false);
  };

  const handleSaveServerUrl = () => {
    const cleaned = serverUrlInput.trim().replace(/\/+$/, '');
    if (cleaned) {
      localStorage.setItem('ROUTEX_API_URL', cleaned);
      setServerSavedNotice(true);
      probeEndpointHealth(cleaned);
      setTimeout(() => {
        setServerSavedNotice(false);
        setServerModalOpen(false);
      }, 800);
    }
  };

  // Fetch Core Data incrementally without overlapping calls
  const fetchData = useCallback(async () => {
    if (isFetchingRef.current) return;
    isFetchingRef.current = true;
    try {
      setLoading(true);
      let anySucceeded = false;

      await Promise.all([
        opsService.getAnalytics()
          .then((data) => { if (data) { setAnalytics(data); anySucceeded = true; } })
          .catch((err) => { console.warn("Analytics fetch error:", err); }),
        opsService.getJunctions()
          .then((data) => { if (data) { setJunctions(data); anySucceeded = true; } })
          .catch((err) => { console.warn("Junctions fetch error:", err); }),
        opsService.getRequests()
          .then((data) => { if (data) { setActiveRequests(data); anySucceeded = true; } })
          .catch((err) => { console.warn("Requests fetch error:", err); }),
        opsService.getAlerts()
          .then((data) => { if (data) { setAlerts(data); anySucceeded = true; } })
          .catch((err) => { console.warn("Alerts fetch error:", err); }),
        aiService.getStatus()
          .then((data) => { if (data) { setAiStatus(data); } })
          .catch((err) => { console.warn("AI status fetch error:", err); }),
        opsService.getDevices()
          .then((data) => { if (data) { setDevices(data); anySucceeded = true; } })
          .catch((err) => { console.warn("Devices fetch error:", err); }),
      ]);

      if (!anySucceeded) {
        setFetchError(`Unable to connect to RouteX backend at ${getBaseUrl()}`);
      } else {
        setFetchError(null);
        setLastTelemetryTime(new Date().toLocaleTimeString());
      }
    } catch (err) {
      console.error("Data refresh failed", err);
      setFetchError(`Data refresh error: ${err.message || 'Network error'}`);
    } finally {
      isFetchingRef.current = false;
      setLoading(false);
    }
  }, []);

  // Validate stored JWT session & handle unauthorized auto-logout
  useEffect(() => {
    const onUnauthorized = () => {
      authService.logout();
      setUser(null);
      setLoginError('Session expired or unauthorized. Please authenticate again.');
    };
    window.addEventListener('routex:unauthorized', onUnauthorized);
    if (localStorage.getItem('ROUTEX_TOKEN')) {
      authService.getCurrentUser()
        .then((freshUser) => {
          if (freshUser) {
            setUser(freshUser);
            localStorage.setItem('ROUTEX_USER', JSON.stringify(freshUser));
          }
        })
        .catch(() => {
          // 401 is handled by interceptor/event; network errors preserve offline session view
        });
    }
    return () => window.removeEventListener('routex:unauthorized', onUnauthorized);
  }, []);

  // Network Status Monitor (Detects cellular / Wi-Fi drops and recovery)
  useEffect(() => {
    const unsub = subscribeNetworkStatus((online) => {
      setNetworkOnline(online);
      if (online) {
        probeEndpointHealth();
        if (user) fetchData();
      }
    });
    return unsub;
  }, [user]);

  useEffect(() => {
    if (user) {
      fetchData();
      const interval = setInterval(fetchData, 6000);
      return () => clearInterval(interval);
    }
  }, [user]);

  // WebSocket for Live Push Events with Backoff Auto-Reconnect
  useEffect(() => {
    if (!user) {
      setWsState('DISCONNECTED');
      return;
    }
    let ws = null;
    let reconnectTimer = null;
    let heartbeatTimer = null;
    let isSubscribed = true;
    let retryCount = 0;

    const connectWs = () => {
      if (!isSubscribed) return;
      setWsState(retryCount === 0 ? 'CONNECTING' : 'RECONNECTING');
      const wsUrl = getWsUrl({ includeToken: true });

      try {
        ws = new WebSocket(wsUrl);
        ws.onopen = () => {
          if (!isSubscribed) return;
          setWsState('LIVE');
          setLastTelemetryTime(new Date().toLocaleTimeString());
          retryCount = 0;
          if (heartbeatTimer) clearInterval(heartbeatTimer);
          heartbeatTimer = setInterval(() => {
            if (ws && ws.readyState === WebSocket.OPEN) {
              ws.send('ping');
            }
          }, 25000);
        };
        ws.onclose = (closeEvent) => {
          if (heartbeatTimer) {
            clearInterval(heartbeatTimer);
            heartbeatTimer = null;
          }
          if (!isSubscribed) return;
          if (closeEvent?.code === 1008) {
            // Token rejected by server; avoid reconnect storm and verify session state
            setWsState('DISCONNECTED');
            return;
          }
          setWsState('RECONNECTING');
          const delay = Math.min(10000, 1500 * Math.pow(1.5, retryCount) + Math.random() * 500);
          retryCount++;
          reconnectTimer = setTimeout(connectWs, delay);
        };
        ws.onerror = () => {
          if (!isSubscribed) return;
          if (ws) ws.close();
        };
        ws.onmessage = (event) => {
          if (!isSubscribed) return;
          setLastTelemetryTime(new Date().toLocaleTimeString());
          try {
            const payload = JSON.parse(event.data);
            if (!payload?.event || payload.event === 'pong' || payload.event === 'CONNECTED') return;
            if (payload.event === 'SIMULATION_TICK' || payload.event === 'SIMULATION_STATE_CHANGE') {
              // Forward high-frequency simulation frames directly without triggering a DB poll storm
              window.dispatchEvent(new CustomEvent('routex:simulation_update', { detail: payload.data }));
              return;
            }
            fetchData();
          } catch (e) {}
        };
      } catch (e) {
        setWsState('DISCONNECTED');
        const delay = Math.min(10000, 2000 * Math.pow(1.5, retryCount));
        retryCount++;
        reconnectTimer = setTimeout(connectWs, delay);
      }
    };

    connectWs();

    return () => {
      isSubscribed = false;
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (ws) ws.close();
      setWsState('DISCONNECTED');
    };
  }, [user]);

  const handleLogin = async (e) => {
    e.preventDefault();
    try {
      setLoginLoading(true);
      setLoginError('');
      const data = await authService.login(loginEmail, loginPassword);
      setUser(data.user);
    } catch (err) {
      setLoginError(formatAuthError(err));
    } finally {
      setLoginLoading(false);
    }
  };

  const handleLogout = () => {
    authService.logout();
    setUser(null);
  };

  // Get active tab title for breadcrumbs
  const currentNav = NAV_GROUPS.flatMap(g => g.items).find(i => i.id === activeTab);
  const activeTitle = currentNav ? currentNav.label : 'Operations Overview';

  // Computed Unified Fleet Connection Indicator
  const connectionIndicator = !networkOnline
    ? { label: 'OFFLINE', color: 'text-rose-400 bg-rose-500/10 border-rose-500/30', dot: 'bg-rose-500' }
    : fetchError && fetchError.includes('401')
    ? { label: 'UNAUTHORIZED', color: 'text-rose-400 bg-rose-500/10 border-rose-500/30', dot: 'bg-rose-500' }
    : endpointHealth.status === 'TIMEOUT'
    ? { label: 'DEGRADED', color: 'text-yellow-400 bg-yellow-500/10 border-yellow-500/30', dot: 'bg-yellow-400' }
    : endpointHealth.status === 'UNAVAILABLE' && fetchError
    ? { label: 'DISCONNECTED', color: 'text-rose-400 bg-rose-500/10 border-rose-500/30', dot: 'bg-rose-500' }
    : wsState === 'RECONNECTING'
    ? { label: 'RECONNECTING', color: 'text-purple-400 bg-purple-500/10 border-purple-500/30', dot: 'bg-purple-400 animate-ping' }
    : (endpointHealth.status === 'CONNECTED' && wsState === 'LIVE')
    ? { label: 'ONLINE', color: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/30', dot: 'bg-emerald-400 animate-pulse' }
    : endpointHealth.status === 'CONNECTING' || wsState === 'CONNECTING'
    ? { label: 'CONNECTING', color: 'text-amber-400 bg-amber-500/10 border-amber-500/30', dot: 'bg-amber-400 animate-pulse' }
    : endpointHealth.status === 'UNAVAILABLE'
    ? { label: 'DEGRADED', color: 'text-amber-400 bg-amber-500/10 border-amber-500/30', dot: 'bg-amber-400' }
    : { label: 'ONLINE', color: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/30', dot: 'bg-emerald-400 animate-pulse' };

  // Enterprise Command Center Authentication Screen
  if (!user) {
    return (
      <div className="min-h-screen bg-command-bg flex flex-col justify-between p-6 antialiased">
        {/* Top Minimal Branding */}
        <div className="flex items-center justify-between max-w-6xl w-full mx-auto py-2">
          <div className="flex items-center space-x-2.5">
            <div className="w-8 h-8 rounded-lg bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400">
              <ShieldAlert className="w-4 h-4" />
            </div>
            <div>
              <span className="font-bold text-sm tracking-wider text-command-text">RouteX</span>
              <span className="text-[10px] text-command-muted font-mono ml-2 border border-command-border px-1.5 py-0.5 rounded">EOC v2.0</span>
            </div>
          </div>
          <button 
            type="button" 
            onClick={() => setServerModalOpen(!serverModalOpen)}
            className="flex items-center space-x-2 text-xs font-mono text-command-muted px-2.5 py-1 bg-command-surface border border-command-border hover:border-sky-500/50 rounded-lg transition"
            title="Configure Cloud or Local Backend API URL"
          >
            <span className={`w-2 h-2 rounded-full ${
              endpointHealth.status === 'CONNECTED' ? 'bg-emerald-400 animate-pulse' :
              endpointHealth.status === 'CONNECTING' ? 'bg-amber-400 animate-spin' :
              endpointHealth.status === 'TIMEOUT' ? 'bg-amber-500 animate-pulse' :
              'bg-command-red'
            }`}></span>
            <span className="hidden sm:inline text-slate-300">ENDPOINT:</span>
            <span className="font-semibold text-sky-400 max-w-[150px] sm:max-w-[200px] truncate">{getBaseUrl()}</span>
            <span className={`text-[10px] px-1.5 py-0.5 rounded font-mono ${
              endpointHealth.status === 'CONNECTED' ? 'bg-emerald-500/20 text-emerald-300' :
              endpointHealth.status === 'CONNECTING' ? 'bg-amber-500/20 text-amber-300' :
              endpointHealth.status === 'TIMEOUT' ? 'bg-amber-500/20 text-amber-300' :
              'bg-command-red/20 text-command-red'
            }`}>
              {endpointHealth.status === 'CONNECTED' ? `CONNECTED (${endpointHealth.latencyMs}ms)` :
               endpointHealth.status === 'CONNECTING' ? 'CONNECTING...' :
               endpointHealth.status === 'TIMEOUT' ? 'TIMEOUT' :
               'UNAVAILABLE'}
            </span>
            <Settings className="w-3.5 h-3.5 text-slate-400" />
          </button>
        </div>

        {/* Center Card */}
        <div className="w-full max-w-md mx-auto my-auto space-y-4">
          {serverModalOpen && (
            <div className="bg-command-panel border border-sky-500/40 rounded-xl p-4 shadow-command-card space-y-3 animate-fade-in">
              <div className="flex items-center justify-between">
                <span className="text-xs font-bold text-slate-100 flex items-center gap-1.5 font-mono">
                  <Cpu className="w-3.5 h-3.5 text-sky-400" /> Backend API Endpoint
                </span>
                <span className="text-[10px] text-sky-400 font-mono">HTTPS Cloud / LAN / Local</span>
              </div>
              <input 
                type="url"
                value={serverUrlInput}
                onChange={(e) => setServerUrlInput(e.target.value)}
                placeholder="https://routex-api.onrender.com/api"
                className="w-full bg-command-surface border border-command-border rounded-lg px-3 py-2 text-xs text-command-text font-mono focus:border-sky-500 focus:outline-none"
              />
              <div className="flex justify-between items-center pt-1">
                <button 
                  type="button"
                  onClick={() => {
                    localStorage.removeItem('ROUTEX_API_URL');
                    setServerUrlInput(getBaseUrl());
                    setTestResult(null);
                  }}
                  className="text-[11px] text-slate-400 hover:text-slate-200 underline font-mono"
                >
                  Reset Default
                </button>
                <div className="flex items-center space-x-2">
                  <button 
                    type="button"
                    disabled={testingEndpoint}
                    onClick={handleTestEndpoint}
                    className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-sky-500/10 hover:bg-sky-500/20 text-sky-400 border border-sky-500/30 rounded-lg text-xs font-mono transition disabled:opacity-50"
                  >
                    <RefreshCw className={`w-3 h-3 ${testingEndpoint ? 'animate-spin' : ''}`} />
                    <span>{testingEndpoint ? 'Testing...' : 'Test Connection'}</span>
                  </button>
                  <button 
                    type="button"
                    onClick={handleSaveServerUrl}
                    className="px-3.5 py-1.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold rounded-lg text-xs font-mono transition"
                  >
                    {serverSavedNotice ? 'Saved!' : 'Apply URL'}
                  </button>
                </div>
              </div>

              {testResult && (
                <div className={`p-2.5 rounded-lg border font-mono text-xs transition animate-fade-in ${
                  testResult.ok 
                    ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300' 
                    : 'bg-command-red/10 border-command-red/30 text-command-red'
                }`}>
                  <div className="flex items-center justify-between font-semibold">
                    <span>{testResult.ok ? '✓ Reachable & Online' : '✕ Connection Failed'}</span>
                    <span className="text-[10px] text-slate-400">{testResult.latencyMs}ms</span>
                  </div>
                  {testResult.ok && testResult.data ? (
                    <div className="text-[10px] text-slate-300 mt-1 space-y-0.5 border-t border-emerald-500/20 pt-1">
                      <div>Database: <span className={testResult.data.database === 'CONNECTED' ? 'text-emerald-400 font-bold' : 'text-amber-400'}>{testResult.data.database || 'CONNECTED'}</span></div>
                      <div>System: {testResult.data.system || 'RouteX'}</div>
                    </div>
                  ) : (
                    <div className="text-[10px] text-command-red/90 mt-1">
                      Reason: {testResult.error || 'Server unreachable or starting'}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="bg-command-panel border border-command-border rounded-2xl p-8 shadow-command-card space-y-6">
            <div className="text-center space-y-1.5">
              <div className="w-12 h-12 rounded-xl bg-sky-500/10 border border-sky-500/20 flex items-center justify-center mx-auto text-sky-400 mb-3 shadow-command-glow-cyan">
                <ShieldCheck className="w-6 h-6" />
              </div>
              <h1 className="text-lg font-bold text-command-text tracking-tight">Operations Command Gateway</h1>
              <p className="text-xs text-command-subtext">
                Municipal Emergency Traffic Preemption & LoRa Sensor Network
              </p>
            </div>

            {loginError && (
              <div className="p-3 bg-command-red/10 border border-command-red/30 rounded-lg text-xs text-command-red flex items-start space-x-2">
                <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                <span>{loginError}</span>
              </div>
            )}

            <form onSubmit={handleLogin} className="space-y-4">
              <div>
                <label className="block text-[11px] font-medium text-command-subtext mb-1 uppercase tracking-wider font-mono">
                  Operator Identity
                </label>
                <div className="relative">
                  <Mail className="w-4 h-4 text-command-muted absolute left-3 top-3" />
                  <input 
                    type="email" 
                    required
                    value={loginEmail}
                    onChange={(e) => setLoginEmail(e.target.value)}
                    autoCapitalize="none"
                    autoCorrect="off"
                    spellCheck="false"
                    placeholder="operator@routex.org"
                    className="w-full bg-command-surface border border-command-border rounded-lg pl-9 pr-3 py-2.5 text-xs text-command-text placeholder-command-muted focus:outline-none focus:border-sky-500 focus:ring-1 focus:ring-sky-500 transition font-mono"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[11px] font-medium text-command-subtext mb-1 uppercase tracking-wider font-mono">
                  Security Passkey
                </label>
                <div className="relative">
                  <Lock className="w-4 h-4 text-command-muted absolute left-3 top-3" />
                  <input 
                    type="password" 
                    required
                    value={loginPassword}
                    onChange={(e) => setLoginPassword(e.target.value)}
                    autoCapitalize="none"
                    autoCorrect="off"
                    spellCheck="false"
                    className="w-full bg-command-surface border border-command-border rounded-lg pl-9 pr-3 py-2.5 text-xs text-command-text focus:outline-none focus:border-sky-500 focus:ring-1 focus:ring-sky-500 transition font-mono"
                  />
                </div>
              </div>

              <button 
                type="submit" 
                disabled={loginLoading}
                className="w-full py-2.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-bold rounded-lg text-xs tracking-wide transition shadow-command-glow-cyan flex items-center justify-center space-x-2 disabled:opacity-50"
              >
                {loginLoading ? (
                  <>
                    <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                    <span>Verifying Credentials...</span>
                  </>
                ) : (
                  <span>Authenticate & Open Command Console</span>
                )}
              </button>
            </form>

            {!import.meta.env.PROD && (
              <div className="pt-4 border-t border-command-border/60 space-y-2">
                <span className="text-[11px] font-mono text-command-muted block text-center uppercase tracking-wider">
                  Authorized Preset Personas (Dev)
                </span>
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => { setLoginEmail('operator@routex.org'); setLoginPassword(''); }}
                    className="px-2.5 py-2 bg-command-surface hover:bg-command-border/70 rounded-lg border border-command-border text-center text-xs text-command-text transition flex flex-col items-center space-y-0.5"
                  >
                    <span className="font-semibold text-sky-400 text-[11px]">Traffic Commander</span>
                    <span className="text-[9px] text-command-muted font-mono">operator@routex.org</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => { setLoginEmail('driver1@routex.org'); setLoginPassword(''); }}
                    className="px-2.5 py-2 bg-command-surface hover:bg-command-border/70 rounded-lg border border-command-border text-center text-xs text-command-text transition flex flex-col items-center space-y-0.5"
                  >
                    <span className="font-semibold text-emerald-400 text-[11px]">Fleet Medic (AMB-01)</span>
                    <span className="text-[9px] text-command-muted font-mono">driver1@routex.org</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Bottom Disclaimer */}
        <div className="max-w-md w-full mx-auto text-center">
          <p className="text-[11px] text-command-muted">
            Municipal IoT Traffic Safety Research Prototype • Fail-Safe Relays Active
          </p>
        </div>
      </div>
    );
  }

  // Authenticated Command Center Shell
  return (
    <div className="min-h-screen bg-command-bg flex flex-col antialiased selection:bg-sky-500 selection:text-slate-950">
      {/* Top Application Bar */}
      <header className="h-14 bg-command-panel border-b border-command-border px-5 flex items-center justify-between sticky top-0 z-40">
        {/* Left: Breadcrumbs & Current Context */}
        <div className="flex items-center space-x-3">
          <button
            onClick={() => setMobileNavOpen(!mobileNavOpen)}
            className="md:hidden p-1.5 rounded-lg bg-command-surface border border-command-border text-slate-300 hover:text-sky-400 transition"
            title="Toggle Navigation Menu"
          >
            {mobileNavOpen ? <CloseIcon className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
          </button>

          <div className="flex items-center space-x-2">
            <div className="w-7 h-7 rounded-lg bg-sky-500/10 border border-sky-500/30 flex items-center justify-center text-sky-400 font-bold">
              <ShieldAlert className="w-4 h-4" />
            </div>
            <span className="font-bold text-sm tracking-wide text-command-text">RouteX</span>
          </div>

          <ChevronRight className="w-3.5 h-3.5 text-command-muted hidden sm:block" />

          <div className="hidden sm:flex items-center space-x-2">
            <span className="text-xs font-semibold text-command-text">{activeTitle}</span>
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-ping"></span>
          </div>
        </div>

        {/* Center: Live Telemetry Indicator Pills */}
        <div className="hidden lg:flex items-center space-x-3">
          {/* Master Multi-Device Cloud Status */}
          <div className="flex items-center space-x-2 px-3 py-1 bg-command-surface rounded-full text-xs border border-command-border">
            <span className={`w-2 h-2 rounded-full ${connectionIndicator.dot}`}></span>
            <span className="text-command-subtext text-[11px]">System Status:</span>
            <span className={`font-mono text-[11px] font-bold ${connectionIndicator.color.split(' ')[0]}`}>
              {connectionIndicator.label}
            </span>
            {lastTelemetryTime && (
              <span className="text-[10px] text-command-muted font-mono border-l border-command-border/60 pl-2">
                {lastTelemetryTime}
              </span>
            )}
          </div>

          <div className="flex items-center space-x-2 px-3 py-1 bg-command-surface rounded-full text-xs border border-command-border">
            <span className={`w-2 h-2 rounded-full ${analytics?.active_requests > 0 ? 'bg-command-red animate-pulse' : 'bg-command-muted'}`}></span>
            <span className="text-command-subtext text-[11px]">Active Emergency Priority:</span>
            <span className={`font-mono font-bold ${analytics?.active_requests > 0 ? 'text-command-red' : 'text-command-text'}`}>
              {analytics?.active_requests ?? 0}
            </span>
          </div>

          <div className="flex items-center space-x-2 px-3 py-1 bg-command-surface rounded-full text-xs border border-command-border">
            {wsState === 'LIVE' ? (
              <Wifi className="w-3.5 h-3.5 text-emerald-400" />
            ) : wsState === 'RECONNECTING' || wsState === 'CONNECTING' ? (
              <RefreshCw className="w-3.5 h-3.5 text-amber-400 animate-spin" />
            ) : (
              <WifiOff className="w-3.5 h-3.5 text-slate-400" />
            )}
            <span className="text-command-subtext text-[11px]">Telemetry Mesh:</span>
            <span className={`font-mono text-[11px] font-bold ${
              wsState === 'LIVE' ? 'text-emerald-400' :
              wsState === 'RECONNECTING' || wsState === 'CONNECTING' ? 'text-amber-400' :
              'text-slate-400'
            }`}>
              {wsState === 'LIVE' ? 'LIVE WS' : wsState}
            </span>
            {lastTelemetryTime && (
              <span className="text-[10px] text-command-muted font-mono hidden xl:inline border-l border-command-border/60 pl-2">
                {lastTelemetryTime}
              </span>
            )}
          </div>

          <div className="flex items-center space-x-2 px-3 py-1 bg-command-surface rounded-full text-xs border border-command-border">
            <Sparkles className="w-3.5 h-3.5 text-sky-400" />
            <span className="text-command-subtext text-[11px]">AI Advisor:</span>
            <span className={`font-mono text-[11px] font-bold ${aiStatus?.is_configured ? 'text-sky-400' : 'text-slate-400'}`}>
              {aiStatus?.is_configured ? (aiStatus?.model || 'GEMINI 3.5 FLASH') : 'DETERMINISTIC'}
            </span>
          </div>
        </div>

        {/* Right: Actions & User Persona Pill */}
        <div className="flex items-center space-x-3">
          <button 
            onClick={fetchData}
            disabled={loading}
            title="Sync live telemetry"
            className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-command-surface hover:bg-command-border text-command-subtext hover:text-command-text rounded-lg text-xs font-mono transition border border-command-border"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-sky-400' : ''}`} />
            <span className="hidden sm:inline text-[11px]">SYNC</span>
          </button>

          <div className="h-4 w-[1px] bg-command-border hidden sm:block"></div>

          <div className="flex items-center space-x-2.5 pl-1">
            <div className="w-7 h-7 rounded-full bg-sky-500/15 border border-sky-500/30 flex items-center justify-center text-sky-400 text-xs font-bold font-mono">
              {user.full_name ? user.full_name.split(' ').map(n => n[0]).join('').slice(0, 2).toUpperCase() : 'OP'}
            </div>
            <div className="text-left hidden sm:block">
              <span className="text-xs font-semibold text-command-text block leading-tight">{user.full_name || 'Operator'}</span>
              <span className="text-[9px] text-sky-400 font-mono uppercase tracking-wider block font-bold">{user.role}</span>
            </div>
          </div>

          <button 
            onClick={handleLogout}
            title="Disconnect session"
            className="p-1.5 bg-command-surface hover:bg-command-red/15 rounded-lg text-command-subtext hover:text-command-red transition border border-command-border ml-1"
          >
            <LogOut className="w-3.5 h-3.5" />
          </button>
        </div>
      </header>

      {/* Backend Connection Warning Banner */}
      {fetchError && (
        <div className="bg-command-red/10 border-b border-command-red/30 px-6 py-2 flex items-center justify-between text-xs text-command-red animate-pulse">
          <div className="flex items-center space-x-2">
            <AlertTriangle className="w-4 h-4 flex-shrink-0" />
            <span className="font-medium">{fetchError}</span>
          </div>
          <button 
            onClick={fetchData} 
            className="px-2.5 py-0.5 bg-command-red/20 hover:bg-command-red/30 rounded font-semibold text-[11px] transition font-mono"
          >
            RETRY
          </button>
        </div>
      )}

      {/* Layout: Sidebar + Main Content */}
      <div className="flex-1 flex flex-col md:flex-row min-h-0">
        {/* Left Professional Command Sidebar */}
        <aside className={`w-full md:w-64 bg-command-panel border-r border-command-border p-3 flex-col justify-between shrink-0 transition-all ${
          mobileNavOpen ? 'flex' : 'hidden md:flex'
        }`}>
          <div className="space-y-4">
            {NAV_GROUPS.map((group, gIdx) => (
              <div key={gIdx} className="space-y-1">
                <span className="px-3 text-[10px] font-mono font-bold text-command-muted uppercase tracking-wider block mb-1">
                  {group.title}
                </span>
                {group.items.map((item) => {
                  const Icon = item.icon;
                  const isActive = activeTab === item.id;
                  const badgeCount = item.badgeKey && analytics ? analytics[item.badgeKey] : 0;

                  return (
                    <button
                      key={item.id}
                      onClick={() => {
                        navigateToTab(item.id);
                        setMobileNavOpen(false);
                      }}
                      className={`w-full flex items-center justify-between px-3 py-2 rounded-lg text-xs font-medium transition group ${
                        isActive
                          ? 'bg-sky-500/10 text-sky-400 font-semibold border-l-2 border-sky-400 pl-2.5'
                          : 'text-command-subtext hover:bg-command-surface hover:text-command-text'
                      }`}
                    >
                      <div className="flex items-center space-x-2.5">
                        <Icon className={`w-4 h-4 transition ${isActive ? 'text-sky-400' : 'text-command-muted group-hover:text-command-text'}`} />
                        <span>{item.label}</span>
                      </div>
                      {badgeCount > 0 && (
                        <span className="px-1.5 py-0.2 rounded-full bg-command-red/20 text-command-red font-mono text-[10px] font-bold border border-command-red/30">
                          {badgeCount}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            ))}
          </div>

          {/* Sidebar Status Footer */}
          <div className="pt-3 border-t border-command-border/60 text-[10px] font-mono text-command-muted space-y-1">
            <div className="flex items-center justify-between">
              <span>SYSTEM WATCHDOG</span>
              <span className="text-emerald-400 font-bold flex items-center space-x-1">
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
                <span>ARMED</span>
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span>CONTROLLERS</span>
              <span className="text-command-text">{junctions.filter(j => j.is_online).length} / {junctions.length || 5} ONLINE</span>
            </div>
          </div>
        </aside>

        {/* Primary Page Canvas */}
        <main className="flex-1 p-5 md:p-6 overflow-y-auto bg-command-bg">
          <div className="max-w-7xl mx-auto space-y-6">
            {activeTab === 'overview' && (
              <Overview 
                analytics={analytics}
                junctions={junctions}
                activeRequests={activeRequests}
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'requests' && (
              <ActiveRequests 
                requests={activeRequests}
                junctions={junctions}
                user={user}
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'junctions' && (
              <JunctionMonitoring 
                junctions={junctions}
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'routes' && (
              <RoutePlanner 
                junctions={junctions}
              />
            )}

            {activeTab === 'hospitals' && (
              <HospitalFleetRegistry 
                user={user}
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'alerts' && (
              <NearbyVehicleAlerts 
                alerts={alerts}
                junctions={junctions}
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'diagnostics' && (
              <DiagnosticsTesting 
                onRefresh={fetchData}
              />
            )}

            {activeTab === 'reliability' && (
              <ReliabilityMonitor 
                junctions={junctions}
              />
            )}

            {activeTab === 'analytics' && (
              <AnalyticsReports 
                analytics={analytics}
              />
            )}

            {activeTab === 'settings' && (
              <SystemSettings 
                user={user}
                onLogout={handleLogout}
              />
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
