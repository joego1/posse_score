package com.joegoforth.posse_score;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.ContentValues;
import android.content.Intent;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.MediaStore;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.File;

public class MainActivity extends Activity {

    private WebView webView;
    private ProgressBar progressBar;
    private TextView statusText;
    private ValueCallback<Uri[]> fileUploadCallback;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private static final int FILE_CHOOSER_REQUEST = 100;
    private static final int PORT = 5000;
    private static final String SERVER_URL = "http://127.0.0.1:" + PORT;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.webView);
        progressBar = findViewById(R.id.progressBar);
        statusText = findViewById(R.id.statusText);

        // Configure WebView
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);

        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view,
                    ValueCallback<Uri[]> callback,
                    FileChooserParams params) {
                if (fileUploadCallback != null) {
                    fileUploadCallback.onReceiveValue(null);
                }
                fileUploadCallback = callback;
                Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                String[] mimeTypes = {"text/csv", "text/comma-separated-values",
                    "application/csv", "text/plain"};
                intent.putExtra(Intent.EXTRA_MIME_TYPES, mimeTypes);
                startActivityForResult(Intent.createChooser(intent, "Select CSV File"),
                    FILE_CHOOSER_REQUEST);
                return true;
            }
        });

        webView.addJavascriptInterface(new WebAppInterface(), "Android");

        webView.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent,
                    String contentDisposition, String mimetype, long contentLength) {
                DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
                String filename = URLUtil.guessFileName(url, contentDisposition, mimetype);
                request.setTitle(filename);
                request.setDescription("Posse Score export");
                request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                request.setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS, filename);
                String cookies = CookieManager.getInstance().getCookie(url);
                if (cookies != null) {
                    request.addRequestHeader("Cookie", cookies);
                }
                request.addRequestHeader("User-Agent", userAgent);
                DownloadManager dm = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                dm.enqueue(request);
                Toast.makeText(MainActivity.this,
                    "Saving " + filename + " to Downloads", Toast.LENGTH_SHORT).show();
            }
        });

        // Keep screen on while app is active
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        // Acquire wake lock to keep CPU alive when screen blanks
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PosseScore::ServerWakeLock");
        wakeLock.acquire();

        // Keep WiFi active so other devices can reach the server
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
        wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "PosseScore::WifiLock");
        wifiLock.acquire();

        // Hide WebView until server is ready
        webView.setVisibility(View.GONE);
        progressBar.setVisibility(View.VISIBLE);
        statusText.setVisibility(View.VISIBLE);
        statusText.setText("Starting Posse Score...");

        // Start Flask server in background thread
        new Thread(() -> {
            startFlaskServer();
        }).start();

        // Poll until server is ready, then load WebView
        pollServerReady();
    }

    private void startFlaskServer() {
        Python py = Python.getInstance();
        PyObject startupModule = py.getModule("startup");
        startupModule.callAttr("start_server", PORT);
    }

    private void pollServerReady() {
        Handler handler = new Handler(Looper.getMainLooper());
        handler.postDelayed(new Runnable() {
            @Override
            public void run() {
                new Thread(() -> {
                    boolean ready = isServerReady();
                    handler.post(() -> {
                        if (ready) {
                            progressBar.setVisibility(View.GONE);
                            statusText.setVisibility(View.GONE);
                            webView.setVisibility(View.VISIBLE);
                            webView.loadUrl(SERVER_URL);
                        } else {
                            // Try again in 500ms
                            handler.postDelayed(this, 500);
                        }
                    });
                }).start();
            }
        }, 1000); // Initial delay to let server start
    }

    private boolean isServerReady() {
        try {
            java.net.URL url = new java.net.URL(SERVER_URL);
            java.net.HttpURLConnection conn = (java.net.HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(1000);
            conn.setReadTimeout(1000);
            conn.setRequestMethod("GET");
            int code = conn.getResponseCode();
            conn.disconnect();
            return code == 200 || code == 302;
        } catch (Exception e) {
            return false;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER_REQUEST) {
            if (fileUploadCallback != null) {
                Uri[] results = null;
                if (resultCode == RESULT_OK && data != null) {
                    Uri uri = data.getData();
                    if (uri != null) {
                        results = new Uri[]{uri};
                    }
                }
                fileUploadCallback.onReceiveValue(results);
                fileUploadCallback = null;
            }
        }
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        if (wifiLock != null && wifiLock.isHeld()) {
            wifiLock.release();
        }
    }

    @Override
    public void onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    private class WebAppInterface {
        @JavascriptInterface
        public void shareFile(String filePath) {
            File file = new File(filePath);
            if (!file.exists()) {
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                    "File not found: " + filePath, Toast.LENGTH_SHORT).show());
                return;
            }
            Uri contentUri = FileProvider.getUriForFile(
                MainActivity.this,
                getPackageName() + ".fileprovider",
                file);
            Intent shareIntent = new Intent(Intent.ACTION_SEND);
            shareIntent.setType("text/plain");
            shareIntent.putExtra(Intent.EXTRA_STREAM, contentUri);
            shareIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(Intent.createChooser(shareIntent, "Print with..."));
        }

        @JavascriptInterface
        public boolean saveToDownloads(String filePath, String fileName) {
            File src = new File(filePath);
            if (!src.exists()) {
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                    "File not found: " + filePath, Toast.LENGTH_SHORT).show());
                return false;
            }
            try {
                // Use MediaStore.Downloads (Android 10+) so no storage permission is needed.
                // minSdk is 26, so on API 26-28 we fall back to the legacy public dir,
                // which is permitted via WRITE_EXTERNAL_STORAGE (declared maxSdkVersion=28).
                java.io.OutputStream out;
                if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.Q) {
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
                    values.put(MediaStore.Downloads.MIME_TYPE,
                        fileName.toLowerCase().endsWith(".csv") ? "text/csv" : "application/octet-stream");
                    values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                    Uri uri = getContentResolver().insert(
                        MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                    if (uri == null) {
                        runOnUiThread(() -> Toast.makeText(MainActivity.this,
                            "Save failed: could not create file in Downloads", Toast.LENGTH_SHORT).show());
                        return false;
                    }
                    out = getContentResolver().openOutputStream(uri);
                } else {
                    File downloadsDir = Environment.getExternalStoragePublicDirectory(
                        Environment.DIRECTORY_DOWNLOADS);
                    out = new java.io.FileOutputStream(new File(downloadsDir, fileName));
                }
                java.io.InputStream in = new java.io.FileInputStream(src);
                byte[] buf = new byte[4096];
                int len;
                while ((len = in.read(buf)) > 0) {
                    out.write(buf, 0, len);
                }
                in.close();
                out.close();
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                    "Saved " + fileName + " to Downloads", Toast.LENGTH_SHORT).show());
                return true;
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                    "Save failed: " + e.getMessage(), Toast.LENGTH_SHORT).show());
                return false;
            }
        }
    }
}
