from setuptools import Extension, setup

setup(ext_modules=[
    Extension(
        "shucoursehelper._recommender_native",
        ["shucoursehelper/_recommender_native.cpp"],
        language="c++",
        extra_compile_args=["-std=c++17"],
        define_macros=[("Py_LIMITED_API", "0x030A0000")],
        py_limited_api=True,
        optional=True,
    ),
])
