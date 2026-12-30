#!/usr/bin/env python3
"""Patch systemctl3.py to honor '+'/'!' prefixes and PermissionsStartOnly=true."""

from pathlib import Path

SYSTEMCTL_PATH = Path("/rootfs/usr/bin/systemctl")


def main() -> None:
    text = SYSTEMCTL_PATH.read_text(encoding="utf-8")

    old_pre = (
        '            for cmd in conf.getlist(Service, "ExecStartPre", []):\n'
        "                exe, newcmd = self.unitfiles.expand_cmd(cmd, env, conf)\n"
        '                logg.info(" pre-start %s", shell_cmd(newcmd))\n'
        "                forkpid = os.fork()\n"
        "                if not forkpid:\n"
        "                    self.execve_from(conf, newcmd, env) # pragma: no cover"
    )
    new_pre = (
        '            perms_start_only = conf.get(Service, "PermissionsStartOnly", "").lower() in ("true", "yes", "1")\n'
        '            for cmd in conf.getlist(Service, "ExecStartPre", []):\n'
        "                exe, newcmd = self.unitfiles.expand_cmd(cmd, env, conf)\n"
        '                logg.info(" pre-start %s", shell_cmd(newcmd))\n'
        "                forkpid = os.fork()\n"
        "                if not forkpid:\n"
        "                    self.execve_from(conf, newcmd, env, nouser=(exe.nouser or perms_start_only)) # pragma: no cover"
    )
    assert old_pre in text, "ExecStartPre block not found in systemctl3.py"
    text = text.replace(old_pre, new_pre, 1)

    old_sig = "    def execve_from(self, conf: SystemctlConf, cmd: List[str], env: Dict[str, str]) -> NoReturn:"
    new_sig = "    def execve_from(self, conf: SystemctlConf, cmd: List[str], env: Dict[str, str], nouser: bool = False) -> NoReturn:"
    assert old_sig in text, "execve_from signature not found in systemctl3.py"
    text = text.replace(old_sig, new_sig, 1)

    old_setuid = (
        "        runuser = self.unitfiles.get_User(conf)\n"
        "        rungroup = self.unitfiles.get_Group(conf)\n"
        "        xgroups = self.unitfiles.get_SupplementaryGroups(conf)\n"
        "        envs = shutil_setuid(runuser, rungroup, xgroups)"
    )
    new_setuid = (
        "        if nouser:\n"
        "            envs = {}\n"
        "        else:\n"
        "            runuser = self.unitfiles.get_User(conf)\n"
        "            rungroup = self.unitfiles.get_Group(conf)\n"
        "            xgroups = self.unitfiles.get_SupplementaryGroups(conf)\n"
        "            envs = shutil_setuid(runuser, rungroup, xgroups)"
    )
    assert old_setuid in text, "execve_from setuid block not found in systemctl3.py"
    text = text.replace(old_setuid, new_setuid, 1)

    old_get_run = (
        "    if root:\n"
        '        for p in ("/run", "/var/run", "{tmp_var}/run"):\n'
        "            path = p.format(**locals())\n"
        "            if os.path.isdir(path) and os.access(path, os.W_OK):\n"
        "                return path\n"
        '        os.makedirs(path) # "/tmp/run"\n'
        "        return path"
    )
    new_get_run = (
        "    if root:\n"
        '        for p in ("/run", "/var/run", "{tmp_var}/run"):\n'
        "            path = p.format(**locals())\n"
        "            if os.path.isdir(path) and os.access(path, os.W_OK):\n"
        "                return path\n"
        "        if os.geteuid() != 0:\n"
        '            for p in ("/run", "/var/run"):\n'
        "                path = p.format(**locals())\n"
        "                if os.path.isdir(path) and os.access(path, os.R_OK | os.X_OK):\n"
        "                    return path\n"
        '        os.makedirs(path) # "/tmp/run"\n'
        "        return path"
    )
    assert old_get_run in text, "get_RUN block not found in systemctl3.py"
    text = text.replace(old_get_run, new_get_run, 1)

    old_glob = "_only_property: List[str] = []"
    new_glob = "_only_property: List[str] = []\n_value_only: bool = False"
    assert old_glob in text, "_only_property global not found in systemctl3.py"
    text = text.replace(old_glob, new_glob, 1)

    old_init_attr = "        self._only_property = commalist(_only_property)"
    new_init_attr = "        self._only_property = commalist(_only_property)\n        self._value_only = _value_only"
    assert old_init_attr in text, "self._only_property init not found in systemctl3.py"
    text = text.replace(old_init_attr, new_init_attr, 1)

    old_show = '                result += ["%s=%s" % (var, value)]'
    new_show = '                result += ["%s" % value if self._value_only else "%s=%s" % (var, value)]'
    assert old_show in text, "show_units output line not found in systemctl3.py"
    text = text.replace(old_show, new_show, 1)

    old_opt_glob = "    global _now, _preset_mode, _quiet, _root, _show_all, _only_state, _only_type, _only_property, _only_what"
    new_opt_glob = "    global _now, _preset_mode, _quiet, _root, _show_all, _only_state, _only_type, _only_property, _only_what, _value_only"
    assert old_opt_glob in text, "main() global line not found in systemctl3.py"
    text = text.replace(old_opt_glob, new_opt_glob, 1)

    old_opt_add = (
        '    _o.add_option("-p", "--property", metavar="NAME", action="append", dest="only_property", default=_only_property,\n'
        '                  help="Show only properties by this name")'
    )
    new_opt_add = (
        old_opt_add + "\n"
        '    _o.add_option("--value", action="store_true", dest="value_only", default=_value_only,\n'
        '                  help="When showing properties, do not print the property name")'
    )
    assert old_opt_add in text, "--property option block not found in systemctl3.py"
    text = text.replace(old_opt_add, new_opt_add, 1)

    old_opt_assign = "    _only_property = opt.only_property"
    new_opt_assign = "    _only_property = opt.only_property\n    _value_only = bool(opt.value_only)"
    assert old_opt_assign in text, "_only_property assignment not found in systemctl3.py"
    text = text.replace(old_opt_assign, new_opt_assign, 1)

    old_notify_done = (
        '                pid = self.read_mainpid_from(conf)\n'
        '                if pid:\n'
        '                    env["MAINPID"] = strE(pid)\n'
        '                else:\n'
        '                    service_result = "timeout" # "could not start service"'
    )
    new_notify_done = (
        '                pid = self.read_mainpid_from(conf)\n'
        '                if pid:\n'
        '                    env["MAINPID"] = strE(pid)\n'
        '                    if "READY" in results:\n'
        '                        self.write_status_from(conf, AS="active")\n'
        '                else:\n'
        '                    service_result = "timeout" # "could not start service"'
    )
    assert old_notify_done in text, "Type=notify completion block not found in systemctl3.py"
    text = text.replace(old_notify_done, new_notify_done, 1)

    SYSTEMCTL_PATH.write_text(text, encoding="utf-8")
    print("Patched systemctl3.py (+ / PermissionsStartOnly / non-root status read / --value / notify AS=active enabled).")


if __name__ == "__main__":
    main()
