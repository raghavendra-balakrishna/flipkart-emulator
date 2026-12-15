// FastDump: read the screen through UiAutomation WITHOUT waiting for the UI to be idle
// (`uiautomator dump` fails with "could not get idle state" on animated screens such as Flipkart's home).
//
// Runs as a shell process via app_process, exactly like /system/bin/uiautomator: nothing is installed.
//   adb push fastdump.jar /data/local/tmp/
//   CLASSPATH=/data/local/tmp/fastdump.jar:/system/framework/uiautomator.jar app_process /system/bin FastDump ARGS
//
// Modes
//   --find HEX[,HEX...]   Fast. Search visible nodes whose text or content-desc contains each keyword
//                         (keywords UTF-8, hex-encoded; a leading "~" = skip ancestor lookup, for "₹").
//                         One TSV line per hit:
//                         kw_index  text  desc  bounds  click_bounds  row_checked  clickable
//   --serve               Stay running: read one line of HEX[,HEX...] keywords per request from stdin and
//                         answer with the --find output followed by "#end". "q" quits.
//   --tree                Slow (seconds). uiautomator-style XML of all visible nodes.
//   --timing              Also print timings to stderr.
// Build: scripts/build_fastdump.ps1
import android.app.UiAutomation;
import android.graphics.Rect;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

public class FastDump {
    private static final StringBuilder out = new StringBuilder(64 * 1024);

    public static void main(String[] args) throws Exception {
        long t0 = System.nanoTime();
        boolean timing = false, tree = false, serve = false;
        String[] kws = null;
        for (int i = 0; i < args.length; i++) {
            if (args[i].equals("--timing")) timing = true;
            else if (args[i].equals("--tree")) tree = true;
            else if (args[i].equals("--serve")) serve = true;
            else if (args[i].equals("--find") && i + 1 < args.length) kws = decode(args[++i]);
        }
        if (kws == null && !serve) tree = true;

        Class<?> cls = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
        Object wrapper = cls.getDeclaredConstructor().newInstance();
        cls.getMethod("connect").invoke(wrapper);
        try {
            try { cls.getMethod("setCompressedLayoutHeirarchy", boolean.class).invoke(wrapper, false); } // sic
            catch (NoSuchMethodException ignored) { }
            UiAutomation ua = (UiAutomation) cls.getMethod("getUiAutomation").invoke(wrapper);
            long t1 = System.nanoTime();
            if (serve) {
                java.io.BufferedReader in = new java.io.BufferedReader(
                        new java.io.InputStreamReader(System.in, StandardCharsets.UTF_8));
                System.out.println("#ready");
                System.out.flush();
                String line;
                while ((line = in.readLine()) != null) {
                    line = line.trim();
                    if (line.equals("q")) break;
                    if (line.isEmpty()) continue;
                    out.setLength(0);
                    try { find(roots(ua), decode(line)); } catch (Throwable t) { out.append("#error\t").append(t).append('\n'); }
                    out.append("#end\n");
                    System.out.print(out);
                    System.out.flush();
                }
                return;
            }
            List<AccessibilityNodeInfo> roots = roots(ua);

            if (tree) {
                out.append("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">");
                for (AccessibilityNodeInfo r : roots) dump(r, 0);
                out.append("</hierarchy>");
            } else {
                find(roots, kws);
            }
            if (timing) System.err.println("connect_ms=" + (t1 - t0) / 1000000 + " read_ms=" + (System.nanoTime() - t1) / 1000000);
            System.out.print(out);
            System.out.flush();
        } finally {
            cls.getMethod("disconnect").invoke(wrapper);
        }
    }

    private static void find(List<AccessibilityNodeInfo> roots, String[] kws) {
        out.append("#roots\t").append(roots.size()).append('\n');
        for (int k = 0; k < kws.length; k++) {
            boolean noAnc = kws[k].startsWith("~");
            String kw = noAnc ? kws[k].substring(1) : kws[k];
            for (AccessibilityNodeInfo r : roots) {
                List<AccessibilityNodeInfo> hits;
                try { hits = r.findAccessibilityNodeInfosByText(kw); } catch (Throwable t) { continue; }
                if (hits == null) continue;
                for (AccessibilityNodeInfo n : hits) {
                    if (n == null || !n.isVisibleToUser()) continue;
                    hit(k, n, noAnc);
                }
            }
        }
    }

    private static String[] decode(String arg) {
        String[] parts = arg.split(",");
        String[] res = new String[parts.length];
        for (int i = 0; i < parts.length; i++) {
            String h = parts[i];
            byte[] b = new byte[h.length() / 2];
            for (int j = 0; j < b.length; j++) b[j] = (byte) Integer.parseInt(h.substring(2 * j, 2 * j + 2), 16);
            res[i] = new String(b, StandardCharsets.UTF_8);
        }
        return res;
    }

    private static List<AccessibilityNodeInfo> roots(UiAutomation ua) throws InterruptedException {
        List<AccessibilityNodeInfo> roots = new ArrayList<>();
        try { // all interactive windows: popups, bottom sheets, dialogs
            List<AccessibilityWindowInfo> windows = ua.getWindows();
            if (windows != null) for (AccessibilityWindowInfo w : windows) {
                AccessibilityNodeInfo r = w.getRoot();
                if (r != null) roots.add(r);
            }
        } catch (Throwable ignored) { }
        if (roots.isEmpty()) {
            AccessibilityNodeInfo root = null;
            for (int i = 0; i < 20 && root == null; i++) {
                root = ua.getRootInActiveWindow();
                if (root == null) Thread.sleep(100);
            }
            if (root != null) roots.add(root);
        }
        return roots;
    }

    private static void hit(int k, AccessibilityNodeInfo n, boolean noAnc) {
        Rect b = new Rect();
        n.getBoundsInScreen(b);
        AccessibilityNodeInfo click = n;
        if (!noAnc) {
            for (int i = 0; i < 6 && click != null && !click.isClickable(); i++) click = click.getParent();
        }
        Rect cb = new Rect();
        boolean rowChecked = n.isChecked() || n.isSelected();
        if (click != null && click.isClickable()) {
            click.getBoundsInScreen(cb);
            if (!noAnc && !rowChecked) rowChecked = anyChecked(click, new int[]{30});
        }
        out.append(k).append('\t').append(clean(n.getText())).append('\t').append(clean(n.getContentDescription()))
           .append('\t').append(rect(b)).append('\t').append(cb.isEmpty() ? "" : rect(cb))
           .append('\t').append(rowChecked).append('\t').append(n.isClickable()).append('\n');
    }

    private static boolean anyChecked(AccessibilityNodeInfo n, int[] budget) {
        if (n == null || budget[0]-- <= 0) return false;
        if (n.isChecked() || n.isSelected()) return true;
        for (int i = 0; i < n.getChildCount(); i++) {
            AccessibilityNodeInfo c = null;
            try { c = n.getChild(i); } catch (Throwable ignored) { }
            if (anyChecked(c, budget)) return true;
        }
        return false;
    }

    private static String rect(Rect b) {
        return "[" + b.left + "," + b.top + "][" + b.right + "," + b.bottom + "]";
    }

    private static String clean(CharSequence v) {
        if (v == null) return "";
        return v.toString().replace('\t', ' ').replace('\n', ' ').replace('\r', ' ');
    }

    // ── --tree ───────────────────────────────────────────────────────
    private static void dump(AccessibilityNodeInfo n, int depth) {
        if (n == null || depth > 80) return;
        if (depth > 0 && !n.isVisibleToUser()) return;
        Rect b = new Rect();
        n.getBoundsInScreen(b);
        out.append("<node index=\"0\"");
        attr("text", n.getText());
        attr("resource-id", n.getViewIdResourceName());
        attr("class", n.getClassName());
        attr("package", n.getPackageName());
        attr("content-desc", n.getContentDescription());
        out.append(" checked=\"").append(n.isChecked()).append('"');
        out.append(" clickable=\"").append(n.isClickable()).append('"');
        out.append(" selected=\"").append(n.isSelected()).append('"');
        out.append(" bounds=\"").append(rect(b)).append("\">");
        for (int i = 0; i < n.getChildCount(); i++) {
            AccessibilityNodeInfo ch = null;
            try { ch = n.getChild(i); } catch (Throwable ignored) { }
            if (ch != null) dump(ch, depth + 1);
        }
        out.append("</node>");
    }

    private static void attr(String name, CharSequence v) {
        out.append(' ').append(name).append("=\"");
        if (v != null) {
            for (char ch : v.toString().toCharArray()) {
                switch (ch) {
                    case '&': out.append("&amp;"); break;
                    case '<': out.append("&lt;"); break;
                    case '>': out.append("&gt;"); break;
                    case '"': out.append("&quot;"); break;
                    case '\n': out.append("&#10;"); break;
                    default: if (ch >= 0x20 || ch == '\t') out.append(ch);
                }
            }
        }
        out.append('"');
    }
}
