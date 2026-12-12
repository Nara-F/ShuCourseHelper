#include <Python.h>

#include <algorithm>
#include <cstdint>
#include <new>
#include <vector>

namespace {

using Index = std::size_t;
using Word = std::uint64_t;
using Mask = std::vector<Word>;
using Selection = std::vector<Index>;
constexpr Index word_bits = 64;

Word bit(Index i) {
    return Word{1} << (i % word_bits);
}

class Search {
public:
    Search(const std::vector<Selection>& groups, const std::vector<Mask>& conflicts,
           const char* must, Index max_results, Index max_nodes)
        : groups_(groups), conflicts_(conflicts), must_(must),
          max_results_(max_results), max_nodes_(max_nodes),
          words_((conflicts.size() + word_bits - 1) / word_bits),
          suffix_must_(groups.size() + 1),
          suffix_candidates_(groups.size() + 1, Mask(words_)),
          blocked_by_depth_(groups.size() + 1, Mask(words_)) {
        chosen_.reserve(groups.size());
        for (Index gi = groups.size(); gi > 0; --gi) {
            suffix_must_[gi - 1] = suffix_must_[gi];
            suffix_candidates_[gi - 1] = suffix_candidates_[gi];
            bool has_must = false;
            for (Index i : groups_[gi - 1]) {
                has_must = has_must || must_[i];
                suffix_candidates_[gi - 1][i / word_bits] |= bit(i);
            }
            suffix_must_[gi - 1] += has_must;
        }
    }

    const std::vector<Selection>& run() {
        visit(0, blocked_by_depth_[0], 0);
        return results_;
    }

private:
    void visit(Index gi, const Mask& blocked, Index current_must) {
        if (nodes_ >= max_nodes_) {
            return;
        }
        ++nodes_;
        if (results_.size() / 6 >= max_results_ && current_must + suffix_must_[gi] + 1 < best_must_) {
            return;
        }

        if (gi == groups_.size()) {
            if (!chosen_.empty() && blocked == suffix_candidates_[0]) {
                best_must_ = std::max(best_must_, current_must);
                results_.push_back(chosen_);
            }
            return;
        }

        const Selection& group = groups_[gi];
        for (Index i : group) {
            if (blocked[i / word_bits] & bit(i)) {
                continue;
            }
            Mask& next = blocked_by_depth_[gi + 1];
            for (Index word = 0; word < words_; ++word) {
                next[word] = blocked[word] | conflicts_[i][word];
            }
            next[i / word_bits] |= bit(i);
            chosen_.push_back(i);
            visit(gi + 1, next, current_must + (must_[i] != 0));
            chosen_.pop_back();
            if (nodes_ >= max_nodes_) {
                return;
            }
        }

        // Each compatible class in a skipped group must have a compatible
        // later conflict for the selection to have any chance of being maximal.
        const Mask& later = suffix_candidates_[gi + 1];
        for (Index i : group) {
            if (blocked[i / word_bits] & bit(i)) {
                continue;
            }
            Index word = 0;
            while (word < words_ && !(conflicts_[i][word] & later[word] & ~blocked[word])) {
                ++word;
            }
            if (word == words_) {
                return;
            }
        }
        visit(gi + 1, blocked, current_must);
    }

    const std::vector<Selection>& groups_;
    const std::vector<Mask>& conflicts_;
    const char* must_;
    Index max_results_;
    Index max_nodes_;
    Index words_;
    std::vector<Index> suffix_must_;
    std::vector<Mask> suffix_candidates_;
    std::vector<Mask> blocked_by_depth_;
    Selection chosen_;
    std::vector<Selection> results_;
    Index nodes_ = 0;
    Index best_must_ = 0;
};

PyObject* to_python(const std::vector<Selection>& selections) {
    PyObject* result = PyList_New(static_cast<Py_ssize_t>(selections.size()));
    if (result == nullptr) {
        return nullptr;
    }
    for (Index i = 0; i < selections.size(); ++i) {
        const Selection& selection = selections[i];
        PyObject* row = PyList_New(static_cast<Py_ssize_t>(selection.size()));
        if (row == nullptr || PyList_SetItem(result, static_cast<Py_ssize_t>(i), row) < 0) {
            Py_DECREF(result);
            return nullptr;
        }
        for (Index j = 0; j < selection.size(); ++j) {
            PyObject* value = PyLong_FromSize_t(selection[j]);
            if (value == nullptr || PyList_SetItem(row, static_cast<Py_ssize_t>(j), value) < 0) {
                Py_DECREF(result);
                return nullptr;
            }
        }
    }
    return result;
}

PyObject* search(PyObject*, PyObject* args) {
    PyObject* group_list = nullptr;
    PyObject* packed_conflicts = nullptr;
    PyObject* must_flags = nullptr;
    Py_ssize_t max_results = 0;
    Py_ssize_t max_nodes = 0;
    // The y# parser in an abi3 build made with 3.13+ fails on CPython 3.10-3.12.
    if (!PyArg_ParseTuple(args, "O!SSnn:search", &PyList_Type, &group_list,
                          &packed_conflicts, &must_flags,
                          &max_results, &max_nodes)) {
        return nullptr;
    }

    const Py_ssize_t conflict_size = PyBytes_Size(packed_conflicts);
    const Py_ssize_t class_count = PyBytes_Size(must_flags);
    const char* must = PyBytes_AsString(must_flags);
    const auto n = static_cast<Index>(class_count);
    const Index bytes_per_row = (n + 7) / 8;
    if (max_results < 0 || max_nodes < 0 ||
        (n && (static_cast<Index>(conflict_size) / n != bytes_per_row || conflict_size % class_count != 0)) ||
        (!n && conflict_size != 0)) {
        PyErr_SetString(PyExc_ValueError, "Invalid arrangement search dimensions");
        return nullptr;
    }

    try {
        const auto group_count = PyList_Size(group_list);
        std::vector<Selection> groups;
        groups.reserve(static_cast<Index>(group_count));
        std::vector<bool> seen(n);
        for (Py_ssize_t gi = 0; gi < group_count; ++gi) {
            PyObject* py_group = PyList_GetItem(group_list, gi);
            const auto group_size = PyList_Size(py_group);
            if (group_size < 0) {
                return nullptr;
            }
            Selection& group = groups.emplace_back();
            group.reserve(static_cast<Index>(group_size));
            for (Py_ssize_t index = 0; index < group_size; ++index) {
                const auto i = PyLong_AsSize_t(PyList_GetItem(py_group, index));
                if (PyErr_Occurred()) {
                    return nullptr;
                }
                if (i >= n || seen[i]) {
                    PyErr_SetString(PyExc_ValueError, "Invalid class index in arrangement search");
                    return nullptr;
                }
                seen[i] = true;
                group.push_back(i);
            }
        }
        if (std::find(seen.begin(), seen.end(), false) != seen.end()) {
            PyErr_SetString(PyExc_ValueError, "Missing class in arrangement search");
            return nullptr;
        }

        std::vector<Mask> conflicts(n, Mask((n + word_bits - 1) / word_bits));
        const auto* bytes = reinterpret_cast<const unsigned char*>(PyBytes_AsString(packed_conflicts));
        for (Index i = 0; i < n; ++i) {
            for (Index byte = 0; byte < bytes_per_row; ++byte) {
                conflicts[i][byte / 8] |= Word{bytes[i * bytes_per_row + byte]} << (8 * (byte % 8));
            }
        }

        Search searcher(groups, conflicts, must, static_cast<Index>(max_results), static_cast<Index>(max_nodes));
        const std::vector<Selection>* selections = nullptr;
        Py_BEGIN_ALLOW_THREADS
        try {
            selections = &searcher.run();
        } catch (...) {
            Py_BLOCK_THREADS
            throw;
        }
        Py_END_ALLOW_THREADS
        return to_python(*selections);
    } catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
}

PyMethodDef methods[] = {
    {"search", search, METH_VARARGS, "Find maximal choices from ordered grouped course indices."},
    {nullptr, nullptr, 0, nullptr},
};

PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_recommender_native", nullptr, -1, methods,
    nullptr, nullptr, nullptr, nullptr,
};

}  // namespace

PyMODINIT_FUNC PyInit__recommender_native() {
    return PyModule_Create(&module);
}
