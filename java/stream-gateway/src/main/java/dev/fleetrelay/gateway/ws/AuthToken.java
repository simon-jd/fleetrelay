package dev.fleetrelay.gateway.ws;

/**
 * {@code var a struct{ Token string `json:"token"` }; json.Unmarshal(msg.Payload, &a)} with the error ignored
 * (main.go:383-386). Invalid or empty input leaves the token empty; a non-object leaves it empty; each case-folded
 * {@code token} key with a string value assigns it, and {@code null} or a non-string value leaves the previous value.
 */
final class AuthToken {

    private AuthToken() {}

    static String extract(byte[] payload) {
        if (payload == null || payload.length == 0 || !GoScanner.checkValid(payload)) {
            return "";
        }
        int end = payload.length;
        int i = GoScanner.skipWs(payload, 0, end);
        if (payload[i] != '{') {
            return "";
        }
        String token = "";
        i = GoScanner.skipWs(payload, i + 1, end);
        if (payload[i] == '}') {
            return token;
        }
        while (true) {
            int keyEnd = GoScanner.stringEnd(payload, i, end);
            byte[] key = GoScanner.unquote(payload, i, keyEnd);
            i = GoScanner.skipWs(payload, keyEnd, end);
            i = GoScanner.skipWs(payload, i + 1, end);
            int valueEnd = GoScanner.valueEnd(payload, i, end);
            if (EnvelopeDecoder.foldMatches(key, "token")) {
                String s = EnvelopeDecoder.stringValue(payload, i, valueEnd);
                if (s != null) {
                    token = s;
                }
            }
            i = GoScanner.skipWs(payload, valueEnd, end);
            if (payload[i] == '}') {
                return token;
            }
            i = GoScanner.skipWs(payload, i + 1, end);
        }
    }
}
