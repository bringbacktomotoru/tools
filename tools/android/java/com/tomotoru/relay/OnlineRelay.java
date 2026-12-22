package com.tomotoru.relay;

import android.content.Context;
import android.util.Log;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Device-local HTTP adapter to the configured Tomoserver HTTPS origin. */
public final class OnlineRelay {
    private static final String TAG = "TomotoruRelay";
    private static final String CONFIG_ASSET = "tomotoru_online_relay.json";
    private static final int DEFAULT_PORT = 18881;
    private static final int MAX_BODY = 2 * 1024 * 1024;
    private static final int MAX_RESPONSE = 16 * 1024 * 1024;
    private static final int MAX_SXR = 32 * 1024 * 1024;
    private static final int IO_TIMEOUT_MS = 15000;
    private static final int MAX_HEADERS = 16 * 1024;
    private static final Object LOCK = new Object();
    private static boolean started;

    private OnlineRelay() {}

    /** Starts only when the opt-in asset exists and contains a valid HTTPS URL. */
    public static void start(Context context) {
        final Context app = context.getApplicationContext();
        final RelayConfig relayConfig;
        synchronized (LOCK) {
            if (started) return;
            try {
                relayConfig = readConfig(app);
            } catch (Exception invalidOrAbsent) {
                Log.w(TAG, "Missing or invalid online relay configuration");
                return;
            }
            started = true;
        }
        Thread accept = new Thread(new Runnable() {
            @Override public void run() { listen(app, relayConfig); }
        }, "TomotoruOnlineRelay");
        accept.setDaemon(true);
        accept.start();
    }

    private static RelayConfig readConfig(Context context) throws Exception {
        InputStream in = context.getAssets().open(CONFIG_ASSET);
        try {
            byte[] json = readLimited(in, 4096);
            JSONObject object = new JSONObject(new String(json, StandardCharsets.UTF_8));
            String value = object.getString("url");
            int port = object.optInt("port", DEFAULT_PORT);
            if (port < 1 || port > 65535) throw new IOException("invalid relay port");
            URI uri = new URI(value);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null
                    || uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null) {
                throw new IOException("relay URL must be an HTTPS origin and optional path prefix");
            }
            String prefix = uri.getRawPath();
            if (prefix == null || "/".equals(prefix)) prefix = "";
            while (prefix.endsWith("/")) prefix = prefix.substring(0, prefix.length() - 1);
            String origin = "https://" + uri.getRawAuthority();
            return new RelayConfig(origin, prefix, port);
        } finally { in.close(); }
    }

    private static void listen(final Context context, final RelayConfig relayConfig) {
        final ThreadPoolExecutor workers = new ThreadPoolExecutor(
                4, 4, 0L, TimeUnit.MILLISECONDS,
                new ArrayBlockingQueue<Runnable>(12));
        ServerSocket server = null;
        try {
            server = new ServerSocket();
            server.setReuseAddress(true);
            server.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), relayConfig.port), 16);
            while (true) {
                final Socket socket = server.accept();
                try {
                    workers.execute(new Runnable() {
                        @Override public void run() { handle(context, relayConfig, socket); }
                    });
                } catch (RejectedExecutionException saturated) {
                    try { send(socket.getOutputStream(), 503, "Service Unavailable", "text/plain", new byte[0]); }
                    catch (IOException ignored) {}
                    close(socket);
                }
            }
        } catch (IOException failure) {
            Log.e(TAG, "Loopback relay could not start or accept requests", failure);
            synchronized (LOCK) { started = false; }
        } finally {
            if (server != null) try { server.close(); } catch (IOException ignored) {}
            workers.shutdownNow();
        }
    }

    private static void handle(Context context, RelayConfig relayConfig, Socket socket) {
        try {
            socket.setSoTimeout(IO_TIMEOUT_MS);
            InputStream in = new BufferedInputStream(socket.getInputStream());
            OutputStream out = socket.getOutputStream();
            String requestLine = readLine(in, 4096);
            if (requestLine == null) return;
            String[] request = requestLine.split(" ");
            if (request.length != 3 || !("GET".equals(request[0]) || "POST".equals(request[0]))) {
                send(out, 400, "Bad Request", "text/plain", new byte[0]); return;
            }
            String method = request[0];
            String path = request[1];
            if (!path.startsWith("/") || path.indexOf('#') >= 0 || path.indexOf('\\') >= 0) {
                send(out, 400, "Bad Request", "text/plain", new byte[0]); return;
            }
            RequestHeaders headers = readHeaders(in);
            int contentLength = headers.contentLength;
            if (contentLength < 0 || contentLength > MAX_BODY) {
                send(out, 413, "Payload Too Large", "text/plain", new byte[0]); return;
            }
            byte[] body = readExactly(in, contentLength);
            if ("GET".equals(method) && contentLength != 0) {
                send(out, 400, "Bad Request", "text/plain", new byte[0]); return;
            }

            byte[] payload;
            int status;
            String contentType;
            if ("GET".equals(method) && "/health".equals(path)) {
                payload = "{\"status\":\"healthy\",\"relay\":true}".getBytes(StandardCharsets.UTF_8);
                status = 200; contentType = "application/json; charset=utf-8";
            } else if ("GET".equals(method) && ("/pkg.json".equals(path) || "/dl/pkg.json".equals(path))) {
                payload = buildPkgJson(context, relayConfig.port);
                status = 200; contentType = "application/json; charset=utf-8";
            } else if ("GET".equals(method) && isSxrAsset(path)) {
                try {
                    streamSxrAsset(context, "sxr/" + path.substring("/dl/".length()), out);
                } catch (AssetMissing | BodyTooLarge assetError) {
                    throw assetError;
                } catch (IOException streamFailure) {
                    // The response may already be committed; close it without a second status line.
                }
                return;
            } else if (isAllowedUpstream(method, path)) {
                RelayResponse response = forward(relayConfig, method, path, body, headers);
                status = response.status; contentType = response.contentType; payload = response.body;
            } else {
                send(out, 404, "Not Found", "text/plain", new byte[0]); return;
            }
            send(out, status, reason(status), contentType, payload);
        } catch (SocketTimeoutException timeout) {
            try { send(socket.getOutputStream(), 408, "Request Timeout", "text/plain", new byte[0]); }
            catch (IOException ignored) {}
        } catch (AssetMissing missing) {
            try { send(socket.getOutputStream(), 404, "Not Found", "text/plain", new byte[0]); }
            catch (IOException ignored) {}
        } catch (BodyTooLarge large) {
            try { send(socket.getOutputStream(), 502, "Bad Gateway", "text/plain", new byte[0]); }
            catch (IOException ignored) {}
        } catch (IOException failure) {
            try { send(socket.getOutputStream(), 502, "Bad Gateway", "text/plain", new byte[0]); }
            catch (IOException ignored) {}
        } finally { close(socket); }
    }

    private static boolean isSxrAsset(String path) {
        if (!path.startsWith("/dl/") || path.indexOf('?') >= 0) return false;
        String name = path.substring(4);
        return name.matches("[A-Za-z0-9_-]+\\.sxr");
    }

    private static boolean isAllowedUpstream(String method, String path) {
        if ("GET".equals(method)) {
            if ("/setting.json".equals(path) || "/dl/setting.json".equals(path)) return true;
            if (!path.contains("..") && path.matches("/conf/[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}")) return true;
        }
        return "POST".equals(method) && ("/app_kitty/entrance".equals(path)
                || "/app_kitty/main".equals(path) || "/app_kitty/report".equals(path));
    }

    private static byte[] buildPkgJson(Context context, int port) throws IOException {
        byte[] raw = readAsset(context, "sxr/pkg.json", 1024 * 1024);
        String baseUrl = "http://127.0.0.1:" + port;
        try {
            JSONObject pkg = new JSONObject(new String(raw, StandardCharsets.UTF_8));
            JSONObject mainSxr = pkg.optJSONObject("mainsxr");
            if (mainSxr != null) {
                mainSxr.put("url", baseUrl + "/dl/main.sxr");
            }
            JSONArray sxrList = pkg.optJSONArray("sxrlist");
            if (sxrList != null) {
                for (int i = 0; i < sxrList.length(); i++) {
                    JSONObject item = sxrList.optJSONObject(i);
                    if (item != null) {
                        String name = item.optString("sxrname", "");
                        int ver = item.optInt("version", 0);
                        String hex = String.format(Locale.US, "%04x", ver);
                        item.put("url", baseUrl + "/dl/" + name + "-" + hex + ".sxr");
                    }
                }
            }
            return pkg.toString().getBytes(StandardCharsets.UTF_8);
        } catch (JSONException badJson) {
            throw new IOException("invalid sxr/pkg.json asset", badJson);
        }
    }

    private static RelayResponse forward(RelayConfig relayConfig, String method, String path, byte[] body, RequestHeaders headers) throws IOException {
        HttpsURLConnection connection = null;
        try {
            connection = (HttpsURLConnection) new URL(relayConfig.origin + relayConfig.prefix + path).openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(IO_TIMEOUT_MS);
            connection.setReadTimeout(IO_TIMEOUT_MS);
            connection.setRequestMethod(method);
            connection.setRequestProperty("Accept", "application/json, application/octet-stream, */*");
            connection.setRequestProperty("Accept-Encoding", "identity");
            connection.setRequestProperty("Cache-Control", "no-transform");
            if (headers.contentType != null) connection.setRequestProperty("Content-Type", headers.contentType);
            if (headers.authorization != null) connection.setRequestProperty("Authorization", headers.authorization);
            if ("POST".equals(method)) {
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(body.length);
                OutputStream request = connection.getOutputStream();
                request.write(body); request.close();
            }
            int status = connection.getResponseCode();
            if (status >= 300 && status < 400) throw new IOException("unexpected upstream redirect");
            InputStream response = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            byte[] bytes = response == null ? new byte[0] : readLimited(response, MAX_RESPONSE);
            if (response != null) response.close();
            String type = connection.getContentType();
            if (type == null || type.indexOf('\r') >= 0 || type.indexOf('\n') >= 0) type = "application/octet-stream";
            return new RelayResponse(status, type, bytes);
        } finally { if (connection != null) connection.disconnect(); }
    }

    /**
     * AssetInputStream.available() reports the remaining asset bytes, including
     * compressed APK assets. We verify the streamed count against that framing
     * length instead of buffering large SXR files in memory. openFd() is not
     * suitable here: this APK compresses its .sxr assets.
     */
    private static void streamSxrAsset(Context context, String name, OutputStream out) throws IOException {
        InputStream in;
        try { in = context.getAssets().open(name); }
        catch (IOException absent) { throw new AssetMissing(); }
        try {
            int length = in.available();
            if (length < 0 || length > MAX_SXR) throw new BodyTooLarge();
            writeHeaders(out, 200, "OK", "application/octet-stream", length);
            byte[] buffer = new byte[16384];
            int count;
            int total = 0;
            while ((count = in.read(buffer)) != -1) {
                total += count;
                if (total > length || total > MAX_SXR) throw new IOException("asset length mismatch");
                out.write(buffer, 0, count);
            }
            if (total != length) throw new EOFException("SXR asset length mismatch");
            out.flush();
        } finally { in.close(); }
    }

    private static byte[] readAsset(Context context, String name, int limit) throws IOException {
        InputStream in;
        try { in = context.getAssets().open(name); }
        catch (IOException absent) { throw new AssetMissing(); }
        try { return readLimited(in, limit); } finally { in.close(); }
    }

    private static byte[] readLimited(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int count;
        while ((count = in.read(buf)) != -1) {
            if (out.size() + count > limit) throw new BodyTooLarge();
            out.write(buf, 0, count);
        }
        return out.toByteArray();
    }

    private static RequestHeaders readHeaders(InputStream in) throws IOException {
        RequestHeaders headers = new RequestHeaders();
        int total = 0;
        boolean seenLength = false;
        while (true) {
            String line = readLine(in, MAX_HEADERS);
            if (line == null) throw new EOFException("incomplete headers");
            total += line.length() + 2;
            if (total > MAX_HEADERS) throw new IOException("headers too large");
            if (line.length() == 0) return headers;
            int colon = line.indexOf(':');
            if (colon <= 0) throw new IOException("malformed header");
            String key = line.substring(0, colon).trim().toLowerCase(Locale.US);
            String value = line.substring(colon + 1).trim();
            if ("transfer-encoding".equals(key)) throw new IOException("chunked requests unsupported");
            if (value.indexOf('\r') >= 0 || value.indexOf('\n') >= 0) throw new IOException("invalid header value");
            if ("content-type".equals(key)) headers.contentType = value;
            if ("authorization".equals(key)) headers.authorization = value;
            if ("content-length".equals(key)) {
                if (seenLength) throw new IOException("duplicate content-length");
                seenLength = true;
                try { headers.contentLength = Integer.parseInt(value); }
                catch (NumberFormatException bad) { throw new IOException("invalid content-length"); }
                if (headers.contentLength < 0) throw new IOException("invalid content-length");
            }
        }
    }

    private static byte[] readExactly(InputStream in, int size) throws IOException {
        byte[] data = new byte[size];
        int offset = 0;
        while (offset < size) {
            int count = in.read(data, offset, size - offset);
            if (count < 0) throw new EOFException("incomplete request body");
            offset += count;
        }
        return data;
    }

    private static String readLine(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        int c;
        while ((c = in.read()) != -1) {
            if (c == '\n') break;
            if (c == '\r') {
                int next = in.read();
                if (next != '\n') throw new IOException("malformed line ending");
                break;
            }
            if (c < 32 && c != '\t') throw new IOException("control byte in line");
            bytes.write(c);
            if (bytes.size() > limit) throw new IOException("line too long");
        }
        if (c == -1 && bytes.size() == 0) return null;
        return new String(bytes.toByteArray(), StandardCharsets.UTF_8);
    }

    private static void send(OutputStream out, int status, String reason, String type, byte[] body) throws IOException {
        writeHeaders(out, status, reason, type, body.length);
        out.write(body); out.flush();
    }

    private static void writeHeaders(OutputStream out, int status, String reason, String type, int length) throws IOException {
        String headers = "HTTP/1.1 " + status + " " + reason + "\r\n"
                + "Content-Type: " + type + "\r\n"
                + "Content-Length: " + length + "\r\n"
                + "Connection: close\r\nCache-Control: no-transform\r\nX-Content-Type-Options: nosniff\r\n\r\n";
        out.write(headers.getBytes(StandardCharsets.UTF_8));
    }

    private static String reason(int status) {
        return status == 200 ? "OK" : "Upstream Response";
    }
    private static void close(Socket socket) { try { socket.close(); } catch (IOException ignored) {} }
    private static final class RelayConfig {
        final String origin;
        final String prefix;
        final int port;

        RelayConfig(String origin, String prefix, int port) {
            this.origin = origin;
            this.prefix = prefix;
            this.port = port;
        }
    }
    private static final class RequestHeaders {
        int contentLength;
        String contentType;
        String authorization;
    }
    private static final class RelayResponse {
        final int status;
        final String contentType;
        final byte[] body;

        RelayResponse(int status, String contentType, byte[] body) {
            this.status = status;
            this.contentType = contentType;
            this.body = body;
        }
    }
    private static final class AssetMissing extends IOException {}
    private static final class BodyTooLarge extends IOException {}
}
