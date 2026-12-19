import re


class NotFound(Exception):
    """Такого пути нет ни в одном маршруте."""


class MethodNotAllowed(Exception):
    """Путь есть, но для этого HTTP-метода обработчика нет."""



PARAM_RE = re.compile(r"{(\w+)(?::(\w+))?}")


class Route:
    def __init__(self, method, path, handler):
        self.method = method.upper()
        self.path = path
        self.handler = handler
        self.int_params = []
        self.regex = self.compile_path(path)

    def compile_path(self, path):
        """Превращает "/notes/{id:int}" в регулярку ^/notes/(?P<id>\\d+)$"""
        pattern = ""
        last = 0
        for match in PARAM_RE.finditer(path):
            name, type_ = match.group(1), match.group(2)
            pattern += re.escape(path[last:match.start()])
            if type_ == "int":
                pattern += rf"(?P<{name}>\d+)"
                self.int_params.append(name)
            elif type_ is None or type_ == "str":
                pattern += rf"(?P<{name}>[^/]+)"
            else:
                raise ValueError(f"Неизвестный тип параметра: {type_}")
            last = match.end()
        pattern += re.escape(path[last:])
        return re.compile("^" + pattern + "$")

    def match(self, path):
        """Если путь подходит, возвращает словарь параметров, иначе None."""
        m = self.regex.match(path)
        if m is None:
            return None
        params = m.groupdict()
        for name in self.int_params:
            params[name] = int(params[name])
        return params

    def __repr__(self):
        return f"Route({self.method} {self.path} -> {self.handler.__name__})"


class Router:
    def __init__(self):
        self.routes = []

    def add(self, method, path, handler):
        self.routes.append(Route(method, path, handler))

    def resolve(self, method, path):
        method = method.upper()
        path_found = False

        for route in self.routes:
            params = route.match(path)
            if params is None:
                continue
            path_found = True
            if route.method == method:
                return route.handler, params

        if path_found:
            raise MethodNotAllowed(f"{method} {path}")
        raise NotFound(path)
