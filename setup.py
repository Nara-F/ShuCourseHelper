from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class BuildExt(build_ext):
    def build_extensions(self):
        # Windows can use either MSVC or MinGW. Use the selected compiler's syntax.
        standard = "/std:c++17" if self.compiler.compiler_type == "msvc" else "-std=c++17"
        for extension in self.extensions:
            extension.extra_compile_args.append(standard)
        super().build_extensions()


setup(
    cmdclass={"build_ext": BuildExt},
    ext_modules=[
        Extension(
            "shucoursehelper._recommender_native",
            ["shucoursehelper/_recommender_native.cpp"],
            language="c++",
            define_macros=[("Py_LIMITED_API", "0x030A0000")],
            py_limited_api=True,
            optional=True,
        ),
    ],
)
