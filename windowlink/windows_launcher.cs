using System;
using System.ComponentModel;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("WindowLink")]
[assembly: AssemblyProduct("WindowLink")]

internal static class WindowLinkLauncher
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr LoadLibraryEx(string path, IntPtr file, uint flags);

    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, ExactSpelling = true, SetLastError = true)]
    private static extern IntPtr GetProcAddress(IntPtr module, string name);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int PythonMain(int count, IntPtr arguments);

    [STAThread]
    private static int Main(string[] arguments)
    {
        bool check = Array.IndexOf(arguments, "--check-runtime") >= 0;
        try
        {
            string scripts = AppDomain.CurrentDomain.BaseDirectory;
            bool viewer = Array.IndexOf(arguments, "--viewer") >= 0;
            if (viewer)
                scripts = Path.GetFullPath(Path.Combine(scripts, "..", ".."));
            string runtime = Path.Combine(scripts, "WindowLink.python");
            string dll = File.ReadAllText(runtime).Trim();
            if (!Path.IsPathRooted(dll))
                dll = Path.GetFullPath(Path.Combine(scripts, dll));
            string launcher = Path.Combine(scripts, "WindowLink.exe");
            Directory.SetCurrentDirectory(Path.GetFullPath(Path.Combine(scripts, "..", "..")));

            // Resolve the interpreter's dependencies alongside the absolute DLL path.
            IntPtr module = LoadLibraryEx(dll, IntPtr.Zero, 0x00001100);
            if (module == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            IntPtr entry = GetProcAddress(module, "Py_Main");
            if (entry == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            var run = (PythonMain)Marshal.GetDelegateForFunctionPointer(entry, typeof(PythonMain));
            string[] pythonArgs;
            if (check)
                pythonArgs = new[] { launcher, "-E", "-s", "-B", "-c", "import windowlink.__main__" };
            else if (viewer)
                pythonArgs = new[] { launcher, "-E", "-s", "-m", "windowlink", "--viewer" };
            else if (Array.IndexOf(arguments, "--show") >= 0)
                pythonArgs = new[] { launcher, "-E", "-s", "-m", "windowlink", "--show" };
            else
                pythonArgs = new[] { launcher, "-E", "-s", "-m", "windowlink" };
            return StartPython(run, pythonArgs);
        }
        catch (Exception error)
        {
            if (!check)
                MessageBox.Show(error.Message, "WindowLink", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static int StartPython(PythonMain run, string[] arguments)
    {
        var pointers = new IntPtr[arguments.Length + 1];
        IntPtr argv = Marshal.AllocHGlobal(pointers.Length * IntPtr.Size);
        try
        {
            for (int index = 0; index < arguments.Length; index++)
                pointers[index] = Marshal.StringToHGlobalUni(arguments[index]);
            Marshal.Copy(pointers, 0, argv, pointers.Length);
            return run(arguments.Length, argv);
        }
        finally
        {
            foreach (IntPtr pointer in pointers)
                if (pointer != IntPtr.Zero)
                    Marshal.FreeHGlobal(pointer);
            Marshal.FreeHGlobal(argv);
        }
    }
}
