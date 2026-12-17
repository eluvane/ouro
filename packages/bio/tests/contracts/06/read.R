check <- function(ok, message) {
    if (!isTRUE(ok)) stop(message, call. = FALSE)
}

sha256 <- function(bytes) digest::digest(bytes, algo = "sha256", serialize = FALSE)

snapshot <- function(path, pin = NULL) {
    size <- file.size(path)
    check(!dir.exists(path) && !nzchar(Sys.readlink(path)) && size > 0 && size <= 1048576,
          paste("Invalid file or size", path))
    con <- file(path, open = "rb", raw = TRUE)
    on.exit(close(con))
    bytes <- readBin(con, "raw", n = 1048577L)
    check(length(bytes) == size, paste("Incomplete read", path))
    if (!is.null(pin)) {
        check(pin$bytes == as.character(length(bytes)) && sha256(bytes) == pin$sha256,
              paste("E_DIGEST", pin$role, path))
    }
    bytes
}

entries <- function(path) {
    check(dir.exists(path) && !nzchar(Sys.readlink(path)), paste("Invalid directory", path))
    names <- list.files(path, all.files = TRUE)
    check(all(c(".", "..") %in% names), paste("Unreadable directory", path))
    setdiff(names, c(".", ".."))
}

fields <- function(x, expected) {
    check(is.list(x) && identical(names(x), expected), paste("Expected fields", paste(expected, collapse = ", ")))
}

array_size <- function(x, sizes) {
    check(is.list(x) && is.null(names(x)) && length(x) %in% sizes, "Invalid manifest array")
}

scalar <- function(x) is.character(x) && length(x) == 1L && !is.na(x)
valid_id <- function(x) scalar(x) && grepl("\\A[0-9a-f]{64}\\z", x, perl = TRUE)

positive <- function(x, limit) {
    check(scalar(x) && grepl("\\A[1-9][0-9]{0,6}\\z", x, perl = TRUE) && as.integer(x) <= limit,
          "Invalid size in manifest")
    as.integer(x)
}

keys <- function(x, role) {
    check(!anyDuplicated(x) && all(grepl("\\A[A-Za-z0-9._-]{1,128}\\z", x, perl = TRUE)),
          paste("Invalid or duplicate key in", role))
}

output_names <- c(counts = "counts.tsv", samples = "samples.csv", summary = "summary.tsv")

check_files <- function(records, roles, output = FALSE) {
    expected <- if (output) c("bytes", "name", "role", "sha256") else c("bytes", "role", "sha256")
    for (i in seq_along(roles)) {
        r <- records[[i]]
        fields(r, expected)
        positive(r$bytes, 1048576L)
        check(identical(r$role, roles[[i]]) && valid_id(r$sha256), "Invalid file role or digest")
        if (output) check(identical(r$name, output_names[[i]]), "Invalid output name")
    }
}

canonical <- function(x) as.character(jsonlite::toJSON(x, auto_unbox = TRUE))

domain_id <- function(domain, x) {
    sha256(c(charToRaw(domain), as.raw(0), charToRaw(canonical(x))))
}

parse_manifest <- function(bytes, expected_id) {
    check(length(bytes) <= 32768L && all(as.integer(bytes) %in% 33:126), "Invalid manifest size or encoding")
    text <- rawToChar(bytes)
    m <- tryCatch(jsonlite::parse_json(text, simplifyVector = FALSE),
                  error = function(e) stop("Invalid manifest JSON", call. = FALSE))
    fields(m, c("axes", "inputs", "manifest_id", "outputs", "permutation0", "profile",
                "recipe", "recipe_id", "run_id", "schema", "status", "validator"))
    check(identical(m$schema, "ouro.bio.bundle.v1") && identical(m$status, "success") &&
          identical(m$profile, "ouro.bio.counts.v1") && identical(m$validator, "ouro.bio.check-pair.v1"),
          "Unsupported manifest or incomplete run")
    check(valid_id(m$manifest_id) && valid_id(m$recipe_id), "Invalid manifest or recipe digest")
    check(scalar(m$run_id), "Invalid run_id")
    keys(m$run_id, "run_id")
    array_size(m$inputs, 2:3)
    array_size(m$outputs, 3L)
    check_files(m$inputs, c("counts", "samples", "aliases")[seq_along(m$inputs)])
    check_files(m$outputs, names(output_names), output = TRUE)
    fields(m$recipe, c("inputs", "policy", "profile", "validator"))
    policy <- m$recipe$policy
    check(scalar(policy) && policy %in% c("strict", "reorder") &&
          identical(m$recipe$inputs, m$inputs) && identical(m$recipe$profile, m$profile) &&
          identical(m$recipe$validator, m$validator), "Inconsistent recipe")

    fields(m$axes, c("features", "orientation", "sample_ids"))
    check(identical(m$axes$orientation, "genes-by-samples"), "Invalid orientation")
    features <- positive(m$axes$features, 32768L)
    array_size(m$axes$sample_ids, 1:128)
    ids <- vapply(m$axes$sample_ids, identity, character(1))
    keys(ids, "sample_ids")
    array_size(m$permutation0, length(ids))
    check(all(vapply(m$permutation0, is.numeric, logical(1))), "Invalid permutation type")
    positions <- vapply(m$permutation0, identity, numeric(1)) + 1
    check(all(sort(positions) == seq_along(ids)) &&
          (policy == "reorder" || all(positions == seq_along(ids))), "Invalid permutation or policy")

    check(identical(text, canonical(m)), "Noncanonical manifest")
    check(identical(m$recipe_id, domain_id("ouro.recipe.v1", m$recipe)), "Invalid recipe_id")
    body <- m[names(m) != "manifest_id"]
    check(identical(m$manifest_id, domain_id("ouro.manifest.v1", body)), "Invalid manifest_id")
    if (!is.null(expected_id)) {
        check(valid_id(expected_id) && identical(m$manifest_id, expected_id), "Unexpected manifest_id")
    }
    list(doc = m, ids = ids, features = features, positions = as.integer(positions))
}

records <- function(bytes, n, output, role) {
    check(!any(bytes == as.raw(0)), paste("NUL in", role))
    text <- rawToChar(bytes)
    Encoding(text) <- "UTF-8"
    check(validUTF8(text) && !grepl("\ufeff", text, fixed = TRUE), paste("Invalid UTF-8 or BOM in", role))
    if (grepl("\r", text, fixed = TRUE)) {
        check(!output && !grepl("(?<!\r)\n|\r(?!\n)", text, perl = TRUE), paste("Invalid CR in", role))
        text <- gsub("\r\n", "\n", text, fixed = TRUE)
    }
    check(!output || endsWith(text, "\n"), paste("Missing final LF in", role))
    rows <- strsplit(text, "\n", fixed = TRUE)[[1L]]
    check(length(rows) == n + 1L && all(nzchar(rows)), paste("Invalid records in", role))
    rows
}

tsv <- function(bytes, n, width, output, role) {
    rows <- records(bytes, n, output, role)
    cells <- strsplit(rows, "\t", fixed = TRUE)
    check(all(lengths(cells) == width) && !any(endsWith(rows, "\t")), paste("Invalid fields in", role))
    matrix(unlist(cells, use.names = FALSE), ncol = width, byrow = TRUE)
}

parse_counts <- function(bytes, axes, output) {
    x <- tsv(bytes, axes$features, length(axes$ids) + 1L, output, "counts")
    check(x[1, 1] == "gene_id", "Invalid counts header")
    ids <- x[1, -1]
    genes <- x[-1, 1]
    keys(ids, "counts")
    keys(genes, "gene_id")
    cells <- x[-1, -1, drop = FALSE]
    pattern <- if (output) "^(0|[1-9][0-9]{0,9})$" else "^[0-9]+$"
    check(all(grepl(pattern, cells, perl = TRUE)), "Invalid count")
    # A column sum is below 2^47 for 32768 U32 counts. Doubles represent it exactly.
    values <- as.numeric(cells)
    check(all(values <= 4294967295), "Count exceeds U32")
    matrix(values, nrow = length(genes), dimnames = list(genes, ids))
}

sample_fields <- c("file", "condition", "type", "number of lanes", "total number of reads", "exon counts")

parse_samples <- function(bytes, n, output) {
    header <- if (output) c("sample_id", sample_fields) else sample_fields
    # End every field with a comma so the last empty field is also a token.
    rows <- paste0(records(bytes, n, output, "samples"), ",")
    pattern <- if (output) '"(?:[^"]++|"")*+",' else '(?:"(?:[^"]++|"")*+"|[^,"]*+),'
    tokens <- regmatches(rows, gregexpr(pattern, rows, perl = TRUE))
    check(all(lengths(tokens) == length(header)) &&
          identical(vapply(tokens, paste0, character(1), collapse = ""), rows), "Invalid sample CSV")
    cells <- unlist(tokens, use.names = FALSE)
    cells <- substr(cells, 1L, nchar(cells) - 1L)
    quoted <- startsWith(cells, '"')
    inner <- substr(cells[quoted], 2L, nchar(cells[quoted]) - 1L)
    cells[quoted] <- gsub('""', '"', inner, fixed = TRUE)
    x <- matrix(cells, ncol = length(header), byrow = TRUE)
    check(identical(x[1, ], header), "Invalid samples header")
    x <- x[-1, , drop = FALSE]
    colnames(x) <- header
    keys(x[, "file"], "file")
    check(all(nzchar(x[, "condition"])) && all(nzchar(x[, "type"])), "Missing condition or type")
    repeated <- apply(x[, sample_fields, drop = FALSE], 1, function(row) identical(unname(row), sample_fields))
    check(!any(repeated), "Repeated samples header")
    x
}

check_summary <- function(bytes, counts) {
    x <- tsv(bytes, ncol(counts), 3L, TRUE, "summary")
    check(identical(x[1, ], c("sample_id", "total", "nonzero")) &&
          identical(x[-1, 1], colnames(counts)) &&
          identical(x[-1, 2], sprintf("%.0f", unname(colSums(counts)))) &&
          identical(x[-1, 3], sprintf("%.0f", unname(colSums(counts != 0)))), "Invalid summary")
}

check_parents <- function(root, axes, counts, samples) {
    inputs <- axes$doc$inputs
    hashes <- vapply(inputs, function(x) x$sha256, character(1))
    present <- entries(root)
    check(all(present %in% hashes), "Unexpected source file")
    sources <- lapply(inputs, function(pin) {
        if (pin$sha256 %in% present) snapshot(file.path(root, pin$sha256), pin)
    })
    if (!all(hashes %in% present)) return("BytesMatched")
    original <- parse_counts(sources[[1]], axes, FALSE)
    metadata <- parse_samples(sources[[2]], length(axes$ids), FALSE)
    check(identical(metadata, samples[, sample_fields, drop = FALSE]), "Source metadata mismatch")
    target <- unname(metadata[, "file"])
    if (length(inputs) == 3L) {
        aliases <- tsv(sources[[3]], length(target), 2L, FALSE, "aliases")
        check(identical(aliases[1, ], c("file", "sample_id")), "Invalid aliases header")
        keys(aliases[-1, 1], "aliases.file")
        keys(aliases[-1, 2], "aliases.sample_id")
        target <- aliases[-1, 2][match(target, aliases[-1, 1])]
    }
    check(identical(target, axes$ids) && identical(match(target, colnames(original)), axes$positions) &&
          identical(original[, axes$positions, drop = FALSE], counts), "Source alignment mismatch")
    "RelationRechecked"
}

check_pasilla <- function(path, axes, counts, samples) {
    ref <- jsonlite::parse_json(rawToChar(snapshot(path)), simplifyVector = TRUE)
    m <- axes$doc
    pins <- c(ref$inputs, ref$outputs)
    files <- c(m$inputs, m$outputs)
    check(length(files) == 6L, "Expected pasilla inputs and outputs")
    for (i in seq_along(files)) {
        check(files[[i]]$sha256 == pins[[i]]$sha256 && files[[i]]$bytes == as.character(pins[[i]]$bytes),
              paste("Wrong pasilla file", names(pins)[i]))
    }
    x <- ref$expected
    treated <- samples[, "condition"] == "treated"
    original <- counts[, order(axes$positions), drop = FALSE]
    check(identical(axes$ids, x$sample_ids) && all(axes$positions - 1L == x$permutation0) &&
          nrow(counts) == x$genes && ncol(counts) == x$samples &&
          all(colSums(counts) == x$totals) && all(colSums(counts != 0) == x$nonzero) &&
          sum(counts) == x$total && sum(counts == 0) == x$zero_cells &&
          sum(rowSums(counts) == 0) == x$zero_rows && max(counts) == x$maximum &&
          all(counts["FBgn0000008", ] == x$FBgn0000008) &&
          sum(counts[, treated]) == x$treated && sum(original[, treated]) == x$positional_treated,
          "Wrong pasilla result")
}

read_bundle <- function(directory, expected_id = NULL, pasilla = NULL) {
    files <- entries(directory)
    check(setequal(setdiff(files, "sources"), c(output_names, "manifest.json")), "Invalid bundle files")
    axes <- parse_manifest(snapshot(file.path(directory, "manifest.json")), expected_id)
    m <- axes$doc
    outputs <- lapply(m$outputs, function(pin) snapshot(file.path(directory, pin$name), pin))
    counts <- parse_counts(outputs[[1]], axes, TRUE)
    samples <- parse_samples(outputs[[2]], length(axes$ids), TRUE)
    check(identical(colnames(counts), axes$ids) && identical(unname(samples[, "sample_id"]), axes$ids),
          "Inconsistent sample order")
    if (length(m$inputs) == 2L) check(identical(unname(samples[, "file"]), axes$ids), "Missing alias map")
    check_summary(outputs[[3]], counts)
    level <- "BytesMatched"
    if ("sources" %in% files) {
        level <- check_parents(file.path(directory, "sources"), axes, counts, samples)
    }
    if (!is.null(pasilla)) check_pasilla(pasilla, axes, counts, samples)
    data <- S4Vectors::DataFrame(as.data.frame(samples, optional = TRUE, stringsAsFactors = FALSE),
                                 row.names = axes$ids, check.names = FALSE)
    object <- SummarizedExperiment::SummarizedExperiment(
        assays = list(counts = counts), colData = data,
        metadata = list(verification = level, manifest_id = m$manifest_id))
    columns <- SummarizedExperiment::colData(object)
    check(identical(SummarizedExperiment::assay(object, "counts"), counts) &&
          identical(rownames(columns), axes$ids) && identical(colnames(columns), colnames(samples)) &&
          identical(unname(as.matrix(columns)), unname(samples)), "Invalid experiment data or axes")
    object
}

main <- function(args) {
    pasilla <- NULL
    if ("--pasilla" %in% args) {
        script <- sub("^--file=", "", grep("^--file=", commandArgs(), value = TRUE))
        pasilla <- file.path(dirname(normalizePath(script, mustWork = TRUE)), "..", "01", "manifest.json")
        args <- args[-match("--pasilla", args)]
    }
    check(length(args) %in% 1:2 && !any(startsWith(args, "--")),
          "Usage: Rscript --vanilla read.R DIR [EXPECTED_MANIFEST_ID] [--pasilla]")
    object <- read_bundle(args[[1]], if (length(args) == 2L) args[[2]], pasilla)
    info <- S4Vectors::metadata(object)
    cat(paste(info$verification, info$manifest_id, nrow(object), ncol(object)), "\n", sep = "")
}

if (sys.nframe() == 0L) main(commandArgs(trailingOnly = TRUE))
