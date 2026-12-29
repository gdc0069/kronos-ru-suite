package com.kronosru.app;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * 极简 Supabase PostgREST 客户端（原生 HttpURLConnection，无第三方网络库）
 */
public class SupabaseClient {
    private static String getTable(String baseUrl, String anonKey, String pathAndQuery) throws Exception {
        String cleanUrl = baseUrl.trim();
        while (cleanUrl.endsWith("/")) {
            cleanUrl = cleanUrl.substring(0, cleanUrl.length() - 1);
        }
        String endpoint = cleanUrl + "/rest/v1/" + pathAndQuery;
        HttpURLConnection conn = (HttpURLConnection) new URL(endpoint).openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(10000);
        conn.setReadTimeout(12000);
        String key = anonKey.trim();
        conn.setRequestProperty("apikey", key);
        if (!key.startsWith("sb_")) {
            conn.setRequestProperty("Authorization", "Bearer " + key);
        }
        conn.setRequestProperty("Accept", "application/json");

        int code = conn.getResponseCode();
        InputStream stream = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
        StringBuilder sb = new StringBuilder();
        if (stream != null) {
            try (BufferedReader br = new BufferedReader(new InputStreamReader(stream, StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) {
                    sb.append(line);
                }
            }
        }
        conn.disconnect();

        if (code < 200 || code >= 300) {
            throw new RuntimeException("HTTP " + code + ": " + sb.toString());
        }
        return sb.toString();
    }

    public static String fetchRecentSignals(String baseUrl, String anonKey, int limit) throws Exception {
        return getTable(baseUrl, anonKey, "ru_signals?select=*&order=created_at.desc&limit=" + limit);
    }

    public static String fetchRecentAlerts(String baseUrl, String anonKey, int limit) {
        try {
            return getTable(baseUrl, anonKey, "ru_alert_events?select=*&order=created_at.desc&limit=" + limit);
        } catch (Exception ignored) {
            return "[]";
        }
    }
}
