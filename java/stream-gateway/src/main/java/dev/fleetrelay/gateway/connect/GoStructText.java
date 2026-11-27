package dev.fleetrelay.gateway.connect;

import com.google.protobuf.ListValue;
import com.google.protobuf.NullValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * One-line prototext of a {@link Struct}, matching protobuf-go v1.36.9 {@code prototext.MarshalOptions{Multiline:false}}
 * after {@code detrand.Disable()}. Map keys are sorted by unsigned UTF-8 bytes.
 */
public final class GoStructText {

    private static final Comparator<String> UTF8 = (left, right) -> {
        byte[] a = left.getBytes(StandardCharsets.UTF_8);
        byte[] b = right.getBytes(StandardCharsets.UTF_8);
        int n = Math.min(a.length, b.length);
        for (int i = 0; i < n; i++) {
            int diff = (a[i] & 0xff) - (b[i] & 0xff);
            if (diff != 0) {
                return diff;
            }
        }
        return a.length - b.length;
    };

    private GoStructText() {}

    public static String format(Struct struct) {
        if (struct == null || struct.getFieldsCount() == 0) {
            return "";
        }
        List<String> keys = new ArrayList<>(struct.getFieldsMap().keySet());
        keys.sort(UTF8);
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < keys.size(); i++) {
            if (i > 0) {
                out.append(' ');
            }
            String key = keys.get(i);
            out.append("fields:{key:")
                    .append(quote(key))
                    .append(" value:")
                    .append(formatValue(struct.getFieldsOrThrow(key)))
                    .append('}');
        }
        return out.toString();
    }

    private static String formatValue(Value value) {
        String body = switch (value.getKindCase()) {
            case NUMBER_VALUE -> "number_value:" + formatDouble(value.getNumberValue());
            case STRING_VALUE -> "string_value:" + quote(value.getStringValue());
            case BOOL_VALUE -> "bool_value:" + value.getBoolValue();
            case NULL_VALUE -> "null_value:" + NullValue.NULL_VALUE.name();
            case STRUCT_VALUE -> "struct_value:{" + format(value.getStructValue()) + "}";
            case LIST_VALUE -> "list_value:{" + formatList(value.getListValue()) + "}";
            default -> "";
        };
        return "{" + body + "}";
    }

    private static String formatList(ListValue list) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < list.getValuesCount(); i++) {
            if (i > 0) {
                out.append(' ');
            }
            out.append("values:").append(formatValue(list.getValues(i)));
        }
        return out.toString();
    }

    static String formatDouble(double value) {
        if (Double.isNaN(value)) {
            return "nan";
        }
        if (value == Double.POSITIVE_INFINITY) {
            return "inf";
        }
        if (value == Double.NEGATIVE_INFINITY) {
            return "-inf";
        }
        if (Double.doubleToRawLongBits(value) == Double.doubleToRawLongBits(-0.0)) {
            return "-0";
        }
        if (value == 0.0) {
            return "0";
        }
        boolean negative = value < 0;
        String java = Double.toString(Math.abs(value));
        String go = toGo(java);
        return negative ? "-" + go : go;
    }

    /**
     * Java's {@link Double#toString} is a shortest round-trip with a different exponent cutoff and spelling.
     * Go uses scientific notation when the exponent is below -4 or at least 6, with {@code e} and a signed
     * exponent of at least two digits.
     */
    private static String toGo(String java) {
        String mantissa;
        int exp;
        int e = indexOfExponent(java);
        if (e >= 0) {
            mantissa = java.substring(0, e);
            exp = Integer.parseInt(java.substring(e + 1));
        } else {
            mantissa = java;
            exp = 0;
        }
        mantissa = new BigDecimal(mantissa).stripTrailingZeros().toPlainString();
        int dot = mantissa.indexOf('.');
        String digits;
        int point;
        if (dot < 0) {
            digits = mantissa;
            point = digits.length();
        } else {
            digits = mantissa.substring(0, dot) + mantissa.substring(dot + 1);
            point = dot;
        }
        int zero = 0;
        while (zero < digits.length() - 1 && digits.charAt(zero) == '0') {
            zero++;
        }
        digits = digits.substring(zero);
        point -= zero;
        exp += point - 1;
        int end = digits.length();
        while (end > 1 && digits.charAt(end - 1) == '0') {
            end--;
        }
        digits = digits.substring(0, end);
        if (exp < -4 || exp >= 6) {
            StringBuilder out = new StringBuilder();
            out.append(digits.charAt(0));
            if (digits.length() > 1) {
                out.append('.').append(digits.substring(1));
            }
            out.append('e');
            out.append(exp < 0 ? '-' : '+');
            int abs = Math.abs(exp);
            if (abs < 10) {
                out.append('0');
            }
            out.append(abs);
            return out.toString();
        }
        if (exp >= 0) {
            if (exp + 1 >= digits.length()) {
                return digits + "0".repeat(exp + 1 - digits.length());
            }
            return digits.substring(0, exp + 1) + "." + digits.substring(exp + 1);
        }
        StringBuilder out = new StringBuilder("0.");
        out.append("0".repeat(-exp - 1));
        out.append(digits);
        return out.toString();
    }

    private static int indexOfExponent(String java) {
        int e = java.indexOf('E');
        if (e < 0) {
            e = java.indexOf('e');
        }
        return e;
    }

    static String quote(String value) {
        StringBuilder out = new StringBuilder(value.length() + 2);
        out.append('"');
        for (int i = 0; i < value.length(); ) {
            int cp = value.codePointAt(i);
            i += Character.charCount(cp);
            switch (cp) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (cp < ' ' || cp == 0x7f) {
                        // protobuf-go pads the hex escape to two digits.
                        out.append("\\x").append(hexPad(cp, 2));
                    } else if (cp >= 0x80 && cp <= 0x9f) {
                        // The unicode escape is padded to four hex digits.
                        out.append("\\u").append(hexPad(cp, 4));
                    } else {
                        out.appendCodePoint(cp);
                    }
                }
            }
        }
        out.append('"');
        return out.toString();
    }

    private static String hexPad(int value, int width) {
        String hex = Integer.toHexString(value);
        if (hex.length() >= width) {
            return hex;
        }
        return "0".repeat(width - hex.length()) + hex;
    }
}
